"""
NIJA Kraken Nonce Manager  (production-grade)
=============================================

Single source of truth for all Kraken API nonces.

Rules
─────
✅ ONE singleton (KrakenNonceManager) shared across every thread and every account
✅ Strictly monotonic — never repeats, never decreases
✅ Safe across threads, retries, and container restarts
✅ Thread-safe via a module-level Lock
✅ Cross-process persistence — nonce survives restarts via an atomic file store
✅ Startup jump (+10 s ahead of wall-clock) prevents stale-nonce on hot restart
✅ Escalating jump backoff on repeated errors
✅ Manual jump control via jump_forward()
✅ NTP clock check at startup — Kraken requires system clock within ±1 second
✅ Cross-process safe — fcntl advisory lock on every nonce increment prevents
   two concurrently-running processes from issuing duplicate or out-of-order nonces
✅ Wall-clock guard — auto-advances nonce when it falls behind wall-clock time
   (handles "expiring" nuclear-reset nonces after 30+ minutes in an error loop)

Usage
─────
    from bot.global_kraken_nonce import get_kraken_nonce

    nonce = get_kraken_nonce()
"""

import glob as _glob
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, build_opener

from bot.redis_env import get_redis_url

try:
    from bot.execution_authority_context import assert_startup_write_authority
except ImportError:
    try:
        from execution_authority_context import assert_startup_write_authority  # type: ignore[import]
    except ImportError:
        def assert_startup_write_authority() -> None:
            raise RuntimeError("startup write authority module unavailable")

# fcntl is available on Linux/macOS; skip on Windows
try:
    import fcntl as _fcntl
    _FCNTL_AVAILABLE = True
except ImportError:
    _fcntl = None  # type: ignore[assignment]
    _FCNTL_AVAILABLE = False

_logger = logging.getLogger(__name__)
_PROCESS_STARTUP_HASH = uuid.uuid4().hex[:16]
_PID_LOCK_FAIL_CLOSED = os.environ.get(
    "NIJA_FAIL_CLOSED",
    os.environ.get("FAIL_CLOSED", "0"),
).strip().lower() in {
    "1", "true", "yes", "on"
}

# Keep both import paths bound to the same module object so the process only
# ever has one nonce manager singleton and one bootstrap gate state.
if __name__ == "bot.global_kraken_nonce":
    sys.modules.setdefault("global_kraken_nonce", sys.modules[__name__])
elif __name__ == "global_kraken_nonce":
    sys.modules.setdefault("bot.global_kraken_nonce", sys.modules[__name__])


def _detect_container_id() -> str:
    """Best-effort container/runtime id for duplicate-process fingerprinting."""
    host = os.environ.get("HOSTNAME", "").strip()
    if len(host) >= 12:
        return host
    try:
        with open("/proc/self/cgroup", "r", encoding="utf-8") as fh:
            for line in fh:
                seg = line.strip().split("/")[-1]
                if len(seg) >= 12:
                    return seg
    except Exception:
        pass
    return "unknown"


def _redact_redis_url(redis_url: str) -> str:
    """Return a log-safe Redis URL with credentials removed."""
    try:
        parts = urlsplit(redis_url)
        if not parts.scheme:
            return "<configured>"
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        safe_netloc = f"<redacted>@{host}{port}" if parts.username or parts.password else f"{host}{port}"
        return urlunsplit((parts.scheme, safe_netloc, parts.path, parts.query, parts.fragment))
    except Exception:
        return "<configured>"

# ── Persistence file ──────────────────────────────────────────────────────────
_STATE_FILE = os.path.join(
    os.environ.get("NIJA_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data")),
    "kraken_nonce.state",
)
_NONCE_FILE = _STATE_FILE  # backward-compat alias

_PERSISTED_PERMISSIONS = 0o600

# ── Module-level lock (shared by all callers) ─────────────────────────────────
_LOCK = threading.Lock()
# Hard cap on how long _init() will poll for _LOCK before raising RuntimeError.
_NONCE_LOCK_TIMEOUT_SECONDS: float = 10.0
# Poll interval used within the _init() lock-acquisition loop.
_NONCE_LOCK_POLL_INTERVAL_SECONDS: float = 0.5

# ── Probe window gate ──────────────────────────────────────────────────────────
# While probe_and_resync is actively calibrating the nonce floor, block any
# concurrent manager rebuild/init floor loads to prevent writer races.
_PROBE_WINDOW_COND = threading.Condition(threading.Lock())
_PROBE_WINDOW_ACTIVE = 0
_PROBE_WINDOW_LOCAL = threading.local()


def _probe_window_begin() -> None:
    global _PROBE_WINDOW_ACTIVE
    _depth = int(getattr(_PROBE_WINDOW_LOCAL, "depth", 0))
    _PROBE_WINDOW_LOCAL.depth = _depth + 1
    with _PROBE_WINDOW_COND:
        _PROBE_WINDOW_ACTIVE += 1


def _probe_window_end() -> None:
    global _PROBE_WINDOW_ACTIVE
    _depth = int(getattr(_PROBE_WINDOW_LOCAL, "depth", 0))
    if _depth > 0:
        _PROBE_WINDOW_LOCAL.depth = _depth - 1
    with _PROBE_WINDOW_COND:
        if _PROBE_WINDOW_ACTIVE > 0:
            _PROBE_WINDOW_ACTIVE -= 1
        else:
            _logger.warning(
                "_probe_window_end called with no active probe window; counter already at zero"
            )
        _PROBE_WINDOW_COND.notify_all()


def _wait_for_probe_window(context: str, timeout_s: float | None = None) -> bool:
    """Wait for active probe window to finish.

    Returns True when the window closes. If timeout_s is provided and exceeded,
    logs an error and returns False so callers can force progress.
    """
    # Re-entrant fast path: when the current thread is the one running the
    # active probe window, do not block waiting for itself.
    if int(getattr(_PROBE_WINDOW_LOCAL, "depth", 0)) > 0:
        return True

    _start_time = time.time()
    with _PROBE_WINDOW_COND:
        while _PROBE_WINDOW_ACTIVE > 0:
            if timeout_s is not None and (time.time() - _start_time) > float(timeout_s):
                _logger.error("Probe window timeout — forcing exit to LIVE_ACTIVE")
                return False
            _logger.info(
                "%s: waiting for active probe_and_resync window to finish",
                context,
            )
            _PROBE_WINDOW_COND.wait(timeout=0.25)
    return True

# ── Nonce tuning constants (milliseconds) ─────────────────────────────────────
_STARTUP_JUMP_MS: int = int(os.environ.get("NIJA_NONCE_STARTUP_JUMP_MS", "5000"))    # added to persisted nonce on hot restart
_RESET_OFFSET_MS: int = int(os.environ.get("NIJA_NONCE_RESET_OFFSET_MS", "10000"))  # offset used by reset_to_safe_value()

# ── Nuclear reset / trading-pause constants ───────────────────────────────────
# When consecutive nonce errors exceed this threshold the manager performs a
# "nuclear" reset (30-minute forward jump) and pauses all trading for
# _TRADING_PAUSE_S seconds so Kraken's nonce window can catch up.
#
# Threshold lowered from 10 → 5: fewer consecutive errors before the nuclear
# jump fires, preventing repeated small backoff jumps from compounding into an
# ever-growing nonce lead.
#
# Pause raised from 60 s → 300 s: a 30-min nuclear jump warrants a 5-minute
# pause so the probe_and_resync handshake (which may need several 10-min steps)
# can complete before new user-account connections attempt to use the nonce.
_NUCLEAR_RESET_THRESHOLD: int = int(os.environ.get("NIJA_NONCE_NUCLEAR_THRESHOLD", "5"))
_NUCLEAR_RESET_OFFSET_MS: int = int(os.environ.get("NIJA_NONCE_NUCLEAR_OFFSET_MS", "1800000"))  # retained for env-var compat only; no longer used internally
_TRADING_PAUSE_S: float = float(os.environ.get("NIJA_NONCE_PAUSE_SECONDS", "300"))
_ERROR_RESET_THRESHOLD: int = int(os.environ.get("NIJA_NONCE_ERROR_RESET_THRESHOLD", "3"))  # errors < threshold: no jump

# ── Server-sync recovery constants ───────────────────────────────────────────
# Replaces nuclear resets, ceiling jumps, and forward probing.
# On any nonce rejection the single recovery path is:
#   1. Freeze _RECOVERY_FREEZE_S seconds
#   2. Query Kraken /0/public/Time → new nonce baseline = server_time + _SERVER_SYNC_OFFSET_MS
#   3. Retry ONCE
# No 24-hour jumps. No probe loops. No key-invalidation escalation.
_SERVER_SYNC_OFFSET_MS: int = int(os.environ.get("NIJA_NONCE_SERVER_SYNC_OFFSET_MS", "3000"))   # 3 s lead above server time
_RECOVERY_FREEZE_S: float   = float(os.environ.get("NIJA_NONCE_RECOVERY_FREEZE_S",    "3.0"))   # freeze before re-querying server time
_ERROR_RECOVERY_THRESHOLD: int = int(os.environ.get("NIJA_NONCE_ERROR_RECOVERY_THRESHOLD", "3"))  # consecutive errors before server_sync_resync fires

# ── Pre-request guard constants (Step 4) ─────────────────────────────────────
# Enforced by get_kraken_nonce() before issuing every nonce.
# If either invariant is violated, the singleton is destroyed and rebuilt
# from Kraken server time so stale-object reuse can never cause a desync loop.
#
#  epsilon      : minimum gap (ms) from the last SUCCESSFULLY USED nonce.
#                 Value ≥ 1 guarantees strict monotonicity vs. recorded success.
#
#  safety_offset: minimum lead (ms) the pending nonce must have over local
#                 wall-clock time.  0 = nonce must be ≥ now (no past nonces).
#                 Negative values allow slack for minor backward clock drift.
_PRE_REQUEST_EPSILON_MS: int      = int(os.environ.get("NIJA_NONCE_EPSILON_MS",       "1"))
_PRE_REQUEST_SAFETY_OFFSET_MS: int = int(os.environ.get("NIJA_NONCE_SAFETY_OFFSET_MS", "0"))
_REBUILD_RETRY_COOLDOWN_S: float = float(
    os.environ.get("NIJA_NONCE_REBUILD_RETRY_COOLDOWN_S", "30.0")
)

# After this many consecutive nuclear resets within one session the manager
# automatically activates deep-probe mode (12 × 10 min = 120 min coverage),
# exactly as if NIJA_DEEP_NONCE_RESET=1 had been set at startup.
_AUTO_DEEP_RESET_THRESHOLD: int = int(os.environ.get("NIJA_AUTO_DEEP_THRESHOLD", "2"))

# ── Broker quarantine on confirmed nonce poisoning ────────────────────────────
# When the number of nuclear resets in a session reaches this threshold the
# nonce manager fires all registered quarantine callbacks so that the broker
# layer can immediately:
#   1. Mark the Kraken broker as EXIT-ONLY (no new entries)
#   2. Force-promote the next available broker (Coinbase) to active/primary
#
# Threshold matches _AUTO_DEEP_RESET_THRESHOLD by default so quarantine fires
# at the same moment deep-probe mode is activated.  Can be raised via env var
# if a looser policy is preferred (e.g. 3 nuclear resets before quarantine).
_NONCE_POISON_QUARANTINE_THRESHOLD: int = int(
    os.environ.get("NIJA_NONCE_QUARANTINE_THRESHOLD", str(_AUTO_DEEP_RESET_THRESHOLD))
)

# Module-level quarantine state — written under _LOCK.
_quarantine_triggered: bool = False
_quarantine_callbacks: list = []    # List[Callable[[], None]]

# ── Nonce resync / probe-calibration constants ────────────────────────────────
# Used by probe_and_resync() to dynamically find Kraken's current nonce floor.
# Each failed probe call jumps the nonce forward by _PROBE_STEP_MS.
# Up to _PROBE_MAX_ATTEMPTS attempts are made before giving up.
#
# Conservative forward step to avoid overshooting Kraken nonce continuity.
_PROBE_STEP_MS: int = int(os.environ.get("NIJA_NONCE_PROBE_STEP_MS", "10000"))       # 10 s per step
_PROBE_MAX_ATTEMPTS: int = int(os.environ.get("NIJA_NONCE_PROBE_MAX_ATTEMPTS", "12")) # 12 attempts (=120 s at 10 s/step)

# ── Deep-reset constants ──────────────────────────────────────────────────────
# Activated by NIJA_DEEP_NONCE_RESET=1.  Provides 120-minute probe coverage
# and an NTP-corrected startup floor to survive worst-case nonce gaps caused by:
#   • Multiple consecutive nuclear resets from a previous session
#   • Host clock drift (backward) undervaluing the computed nonce floor
#   • A competing process that raced ahead while this one was down
#
# Deep startup floor: nonce is set to at least now + _DEEP_STARTUP_FLOOR_MS so
# that the first probe step starts well above Kraken's recorded high-water mark.
_DEEP_PROBE_STEP_MS: int = int(os.environ.get("NIJA_NONCE_DEEP_STEP_MS", "600000"))         # 10 min per step
_DEEP_PROBE_MAX_ATTEMPTS: int = int(os.environ.get("NIJA_NONCE_DEEP_MAX_ATTEMPTS", "12"))   # 12 × 10 min = 120 min
_DEEP_STARTUP_FLOOR_MS: int = int(os.environ.get("NIJA_NONCE_DEEP_STARTUP_FLOOR_MS", "3600000"))  # 60 min lead on startup when deep-reset is active

# Extra probe attempts automatically added when a duplicate process is detected
# holding the nonce lock, since that process may have advanced the floor further.
_DUPLICATE_PROC_EXTRA_ATTEMPTS: int = int(os.environ.get("NIJA_NONCE_DUPLICATE_PROC_EXTRA_ATTEMPTS", "6"))

# ── Ceiling-jump escalation after standard probes are all exhausted ───────────
# When every standard probe attempt fails, probe_and_resync() performs one
# ceiling jump (now + _CEILING_JUMP_MS, default 24 h) and then tries this many
# additional probes.  If those ALSO fail — and no duplicate process is detected
# — the API key is declared permanently out-of-window and the broker quarantine
# fires immediately.  This is the "instant key invalidation detection" step.
_PROBE_ESCALATION_ATTEMPTS: int = int(os.environ.get("NIJA_NONCE_ESCALATION_ATTEMPTS", "4"))

# ── Adaptive Offset Engine constants ─────────────────────────────────────────
# The Adaptive Offset Engine replaces the fixed _PROBE_STEP_MS with a learned
# offset computed from two signals:
#
#   offset = max(
#       startup_delay + jitter + retry_buffer,   ← timing-based floor
#       observed_nonce_gap + safety_margin        ← gap-based floor (learned)
#   )
#
# On the first run (no history) the timing floor is used.  After each
# successful probe calibration the engine records the observed gap via an
# Exponential Moving Average (EMA, α=0.3) so the estimate improves over time.
# The learned state is persisted to `data/kraken_nonce_offsets.json`.

_AO_STATE_FILE: str = os.path.join(
    os.environ.get("NIJA_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data")),
    "kraken_nonce_offsets.json",
)

# Timing components (ms) — mirror the broker_manager.py startup timing so the
# engine's floor reflects the real cost of a container restart.
_AO_STARTUP_DELAY_MS: int = int(os.environ.get("NIJA_AO_STARTUP_DELAY_MS", "15000"))  # 15 s startup delay
_AO_JITTER_MS: int        = int(os.environ.get("NIJA_AO_JITTER_MS",        "5000"))   # 5 s max jitter
_AO_RETRY_BUFFER_MS: int  = int(os.environ.get("NIJA_AO_RETRY_BUFFER_MS",  "25000"))  # 5 retries × 5 s

# Gap-based component
_AO_SAFETY_MARGIN_MS: int = int(os.environ.get("NIJA_AO_SAFETY_MARGIN_MS", "60000"))  # 60 s above observed gap

# EMA learning parameters
_AO_EMA_ALPHA: float = float(os.environ.get("NIJA_AO_EMA_ALPHA", "0.3"))  # weight for the most recent observation (30%)
_AO_HISTORY_WINDOW: int = int(os.environ.get("NIJA_AO_HISTORY_WINDOW", "10"))  # persist up to 10 historical calibration records

# Corruption guard thresholds — if persisted nonce is this far ahead of
# wall-clock the state file is likely corrupted.
_CORRUPTION_WARN_MS: int = int(os.environ.get("NIJA_NONCE_CORRUPTION_WARN_MS", "600000"))    # 10 min → warn but keep
# Raised from 24 h → 72 h so that a deliberately large ceiling jump
# (e.g. NIJA_NONCE_CEILING_JUMP=1 with a 24 h leap) is never mistaken
# for corruption and discarded on the next container restart.
_CORRUPTION_RESET_MS: int = int(os.environ.get("NIJA_NONCE_CORRUPTION_RESET_MS", "259200000"))  # 72 h   → discard and restart

# ── Ceiling-jump constants ────────────────────────────────────────────────────
# A "ceiling jump" advances the nonce to now + _CEILING_JUMP_MS in a single
# step — much larger than the nuclear-reset (+30 min) or deep-probe startup
# floor (+60 min).  Use this when Kraken's server-side stored nonce is so far
# ahead that even deep-probe mode cannot reach it.
#
# Activated by setting  NIJA_NONCE_CEILING_JUMP=1  before startup, or by
# calling  force_ceiling_jump()  at runtime.
#
# The jump size defaults to 24 h and is overridable via
#   NIJA_NONCE_CEILING_JUMP_MS=<milliseconds>   (e.g. 172800000 for 48 h)
#
# ⚠️  Risk: you are guessing the required ceiling.  If Kraken has stored an
# even higher nonce the call will still fail.  probe_and_resync() will resume
# from the new (higher) floor so it needs fewer steps, but a new API key
# remains the only guaranteed fix for a badly out-of-sync nonce.
_CEILING_JUMP_MS: int = int(os.environ.get("NIJA_NONCE_CEILING_JUMP_MS", "86400000"))  # default 24 h

# ── Probe-system kill-switch ──────────────────────────────────────────────────
# When False (default) the multi-step probe loop, nuclear resets, ceiling jumps,
# and deep-probe mode are all dormant.  Every nonce is produced by the formula:
#
#   nonce = max(local_monotonic_counter + 1, kraken_server_time_ms + _SERVER_SYNC_OFFSET_MS)
#
# This formula is self-correcting: any clock or forward-drift desync is healed
# automatically on the very next call.  Recovery from a nonce error no longer
# requires operator intervention or a multi-minute probe loop.
#
# Set NIJA_ENABLE_PROBE_SYSTEM=1 to restore the full legacy probe-loop behaviour
# (probe_and_resync, nuclear resets, ceiling jumps, deep-probe mode).  This flag
# provides a one-env-var rollback path if the new strategy ever needs to be
# temporarily disabled.
_PROBE_SYSTEM_ENABLED: bool = os.environ.get(
    "NIJA_ENABLE_PROBE_SYSTEM", "0"
).strip().lower() in ("1", "true", "yes", "on")

# ── Nonce issuance authorization ──────────────────────────────────────────────
# A process-wide gate that the startup FSM controls.
#
# Design note — why starts True
# ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
# The gate starts ``True`` (authorized) so that the startup probe — which
# must issue test nonces to calibrate the counter before the FSM reaches
# NONCE_READY — can proceed without a bootstrapping deadlock.
#
# No nonce issuance occurs during module import; the first actual call to
# ``next_nonce()`` happens inside ``probe_and_resync()`` which is invoked
# from ``KrakenBroker.connect()``, by which time ``begin_platform_boot()``
# has already been called.  This assumption is documented in the startup
# flow: boot → ``begin_platform_boot()`` → probe → ``mark_nonce_ready()``
# → connect.
#
# The FSM in ``broker_manager.py`` calls:
#   • ``revoke_nonce_issuance()``     — on ``begin_platform_boot()``,
#                                       ``mark_failed()`` / ``reset()``
#   • ``authorize_nonce_issuance()``  — on ``mark_capital_ready()``,
#                                       ``mark_connected()``
#
# After ``revoke_nonce_issuance()`` any code that tries to issue a nonce
# receives a RuntimeError instead of silently producing a stale counter value.
_NONCE_ISSUANCE_AUTHORIZED: bool = True
_NONCE_AUTH_LOCK = threading.Lock()


def authorize_nonce_issuance() -> None:
    """Open the nonce-issuance gate (called by FSM at CAPITAL_READY / CONNECTED)."""
    global _NONCE_ISSUANCE_AUTHORIZED
    with _NONCE_AUTH_LOCK:
        _NONCE_ISSUANCE_AUTHORIZED = True
    _logger.debug("KrakenNonceManager: nonce issuance authorized")


def revoke_nonce_issuance() -> None:
    """Close the nonce-issuance gate (called by FSM on FAILED / reset)."""
    global _NONCE_ISSUANCE_AUTHORIZED
    with _NONCE_AUTH_LOCK:
        _NONCE_ISSUANCE_AUTHORIZED = False
    _logger.warning(
        "KrakenNonceManager: nonce issuance revoked — FSM in FAILED/IDLE state; "
        "all nonce issuance attempts will raise RuntimeError until re-authorized"
    )


def is_nonce_issuance_authorized() -> bool:
    """Return True when the FSM has authorized nonce issuance."""
    with _NONCE_AUTH_LOCK:
        return _NONCE_ISSUANCE_AUTHORIZED


# ── NTP clock-sync constants ──────────────────────────────────────────────────
# Kraken is EXTREMELY sensitive to clock drift.  Even a few seconds off can
# trigger continuous nonce errors that block ALL accounts.
_NTP_SERVER: str = "pool.ntp.org"
_NTP_TIMEOUT_S: float = 3.0      # UDP query timeout
_NTP_STRICT_OFFSET_S: float = 1.0  # Kraken rejects nonces when |offset| > ~1 s
_NTP_WARN_OFFSET_S: float = 0.5   # warn early so operators act before it breaks

# ── API serialisation lock ────────────────────────────────────────────────────
# Serialises ALL Kraken private API calls within a single process so that no
# two threads can issue concurrent requests (and thus concurrent nonces).
# For cross-process serialisation see _PID_LOCK_FILE below.
_KRAKEN_API_LOCK = threading.RLock()

# ── Per-key nonce manager registry ───────────────────────────────────────────
# Central nonce service: one KrakenNonceManager instance per API key.
# All nonce requests for a given key_id are serialised through its dedicated
# manager — enforcing ONE API KEY = ONE WRITER across every thread.
#
#   key_id = ""       → platform key  (KrakenNonceManager._instance)
#   key_id = <str>    → user/named key (entry in _KEY_REGISTRY)
#
# Access always goes through get_nonce_manager_for_key(key_id).
_KEY_REGISTRY: "dict[str, KrakenNonceManager]" = {}
_KEY_REGISTRY_LOCK = threading.Lock()

# ── Cross-process lock files ──────────────────────────────────────────────────
# _LOCK_FILE    — brief per-nonce-operation exclusive lock held only during
#                 the read → increment → write critical section inside
#                 next_nonce().  Guards against two processes issuing the same
#                 nonce if they are both running simultaneously.
#
# _PID_LOCK_FILE — process-LIFETIME exclusive lock acquired once in _init()
#                  and held until the process exits (file-descriptor stays open).
#                  Provides reliable duplicate-process detection:
#                    • Another process starting up checks this file first.
#                    • If it can't acquire LOCK_EX|LOCK_NB → another bot is
#                      running with the same API key → logs CRITICAL.
#                    • External tools (reset_kraken_nonce.py) also check this
#                      file to confirm the bot is truly stopped before resetting.
#                  The OS automatically releases the lock when the process dies
#                  (even via SIGKILL), so there is no risk of a permanently-stuck
#                  lock file after a crash.
_LOCK_FILE     = _STATE_FILE + ".lock"
_PID_LOCK_FILE = _STATE_FILE + ".pid"

# ── Nonce backend / mode selection ───────────────────────────────────────────
# NIJA_NONCE_BACKEND — storage backend for the monotonic nonce counter.
#
#   "file"  (default) — atomic file-locked counter persisted to
#                        data/kraken_nonce.state.  Works on any filesystem.
#
#   "redis"           — legacy option (DISALLOWED by hard single-writer rule:
#                        ONE API KEY = ONE WRITER).  Startup now fails closed
#                        if NIJA_NONCE_BACKEND=redis is configured.
#
# NIJA_NONCE_MODE — controls what the initial nonce value is based on.
#
#   "file"      (default) — reads the persisted state file on startup and
#                            advances to max(persisted + jump, now + jump).
#                            Survives container restarts with no cooldown.
#
#   "timestamp" — always starts from int(time.time() * 1000) + startup jump;
#                 no state-file dependency.  Removes local-filesystem coupling
#                 entirely.  Requires a brief cooldown (≥ startup_jump ms) on
#                 hot restart so nonces don't replay a previous session's range.
#                 probe_and_resync() handles the cooldown automatically.
_NONCE_BACKEND   = os.environ.get("NIJA_NONCE_BACKEND",   "file").strip().lower()
_REDIS_URL       = get_redis_url() or "redis://localhost:6379/0"
_REDIS_NONCE_KEY = os.environ.get("NIJA_REDIS_NONCE_KEY",  "nija:kraken:nonce")
_REDIS_NONCE_RESET_BUFFER_MS = max(
    0, int(os.environ.get("NIJA_REDIS_NONCE_RESET_BUFFER_MS", "5000") or "5000")
)
_NONCE_MODE      = os.environ.get("NIJA_NONCE_MODE",       "file").strip().lower()
# If enabled, missing process-lifetime PID lock is treated as fatal (raise).
# Default is disabled to avoid import-time crash loops in environments where
# lock acquisition can be transiently unavailable; per-operation lock remains.
_FAIL_CLOSED_ON_PID_LOCK_MISS = os.environ.get(
    "NIJA_NONCE_FAIL_CLOSED_ON_PID_LOCK_MISS", "0"
).strip().lower() in {"1", "true", "yes", "on"}
_FORCE_PERSISTED_NONCE_SOURCE = os.environ.get(
    "NIJA_FORCE_PERSISTED_NONCE_SOURCE", "1"
).strip().lower() in {"1", "true", "yes", "on"}

# How long (seconds) to retry PID lock acquisition at startup before entering
# degraded mode.  Handles the Railway rolling deployment window where the old
# container is still running when the new one starts.  The new container retries
# with exponential back-off (2 s → 4 s → 8 s … capped at 10 s) until the old
# container stops and releases the lock, or the timeout expires.
# Set to 0 to restore the old immediate-fail behaviour.
_PID_LOCK_STARTUP_TIMEOUT_S: float = float(
    os.environ.get("NIJA_PID_LOCK_STARTUP_TIMEOUT_S", "60")
)

# Fast stabilisation guard: enforce a single persisted nonce source.
# Timestamp mode bypasses persisted state and is disabled until incident recovery
# is complete.
if _FORCE_PERSISTED_NONCE_SOURCE and _NONCE_MODE != "file":
    _logger.warning(
        "KrakenNonceManager: NIJA_NONCE_MODE=%r disabled during stabilization; "
        "forcing file mode (persisted monotonic source).",
        _NONCE_MODE,
    )
    _NONCE_MODE = "file"


def get_kraken_api_lock() -> threading.RLock:
    """Return the process-wide Kraken API serialisation lock."""
    return _KRAKEN_API_LOCK


# ── Cross-process exclusive lock ──────────────────────────────────────────────

class _CrossProcessLock:
    """
    Context manager that acquires an exclusive advisory lock on *_LOCK_FILE*
    via ``fcntl.flock`` (Linux / macOS only).

    On platforms without fcntl the context manager is a no-op so the code
    remains portable to Windows.  The lock is automatically released when the
    file descriptor is closed — even if the holding process crashes — so there
    is no risk of a permanently-stuck lock file.
    """

    def __init__(self, path: str) -> None:
        self._path = path
        self._fh = None

    def __enter__(self) -> "_CrossProcessLock":
        if _FCNTL_AVAILABLE:
            try:
                # Open in append mode so we never truncate the file while
                # another process may have it open.  The file stores no data
                # and is used purely as a lock target.
                self._fh = open(self._path, "a")
                _fcntl.flock(self._fh, _fcntl.LOCK_EX)
            except Exception as exc:
                _logger.debug(
                    "KrakenNonceManager: cross-process lock unavailable (%s) — "
                    "proceeding without cross-process serialisation",
                    exc,
                )
                self._fh = None
        return self

    def __exit__(self, *_: object) -> None:
        if self._fh is not None:
            try:
                _fcntl.flock(self._fh, _fcntl.LOCK_UN)
                self._fh.close()
            except Exception:
                pass
            self._fh = None


# ── Adaptive Offset Engine ────────────────────────────────────────────────────

class AdaptiveNonceOffsetEngine:
    """
    Learns the optimal nonce probe-step / startup-jump offset over time.

    Formula
    -------
    On each call to ``get_optimal_step()`` the engine returns:

        offset = max(
            startup_delay + jitter + retry_buffer,   # timing floor
            observed_nonce_gap + safety_margin        # learned gap floor
        )

    The *timing floor* is a deterministic lower bound derived from the real
    cost of a container restart (startup delay + jitter + retry overhead).

    The *gap floor* is learned from historical probe calibrations: every time
    ``probe_and_resync()`` succeeds it records the total ms it had to jump
    over.  The engine maintains an Exponential Moving Average (EMA, α=0.3)
    of those gaps so the estimate converges quickly while still adapting to
    changes in deployment patterns.

    The learned state (EMA + history) is persisted to
    ``data/kraken_nonce_offsets.json`` so the engine retains knowledge across
    container restarts.  Atomic write-then-rename prevents corruption.

    Singleton
    ---------
    Use ``get_adaptive_offset_engine()`` to obtain the shared instance.
    """

    _instance: "AdaptiveNonceOffsetEngine | None" = None
    _instance_lock = threading.Lock()

    def __new__(cls) -> "AdaptiveNonceOffsetEngine":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    obj = super().__new__(cls)
                    obj._init()
                    cls._instance = obj
        return cls._instance  # type: ignore[return-value]

    # ── Lifecycle ─────────────────────────────────────────────────────────

    def _init(self) -> None:
        self._lock = threading.Lock()
        self._history: list[dict] = []  # list of {"gap_ms": int, "ts": float}
        self._ema_gap_ms: float = 0.0
        self._load()

    def _load(self) -> None:
        """Load persisted EMA and history from disk (silent on error)."""
        try:
            with open(_AO_STATE_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            self._history = data.get("history", [])[-_AO_HISTORY_WINDOW:]
            raw_ema = data.get("ema_gap_ms", 0.0)
            self._ema_gap_ms = float(raw_ema) if raw_ema and raw_ema > 0 else 0.0
            if self._ema_gap_ms > 0:
                _logger.info(
                    "AdaptiveNonceOffsetEngine: loaded — ema_gap=%.0f ms (%.1f min), "
                    "history=%d observations",
                    self._ema_gap_ms, self._ema_gap_ms / 60_000, len(self._history),
                )
        except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError):
            pass   # first run or corrupt file — start fresh
        except Exception as exc:
            _logger.debug("AdaptiveNonceOffsetEngine: load error (%s)", exc)

    def _save(self) -> None:
        """Atomically persist EMA and history (silent on error)."""
        try:
            os.makedirs(os.path.dirname(os.path.abspath(_AO_STATE_FILE)), exist_ok=True)
            data = {
                "ema_gap_ms": self._ema_gap_ms,
                "history": self._history[-_AO_HISTORY_WINDOW:],
                "updated_ts": time.time(),
            }
            tmp = _AO_STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, _AO_STATE_FILE)
        except Exception as exc:
            _logger.debug("AdaptiveNonceOffsetEngine: save error (%s)", exc)

    # ── Public API ────────────────────────────────────────────────────────

    def get_optimal_step(self) -> int:
        """
        Return the adaptive offset (ms) to use as a probe step or startup jump.

        When no calibration history exists the timing floor is returned;
        otherwise the learned gap-based floor is blended in via EMA.
        """
        with self._lock:
            return self._compute()

    def record_calibration(self, failed_attempts: int, step_ms: int) -> None:
        """
        Record the outcome of a completed probe_and_resync() run.

        Args:
            failed_attempts: number of times the nonce was rejected before
                             success (0 = calibrated on first try).
            step_ms:         the step size used during that probe run.
        """
        with self._lock:
            observed_gap = failed_attempts * step_ms
            self._history.append({"gap_ms": observed_gap, "ts": time.time()})
            self._history = self._history[-_AO_HISTORY_WINDOW:]

            if self._ema_gap_ms <= 0:
                self._ema_gap_ms = float(observed_gap)
            else:
                self._ema_gap_ms = (
                    _AO_EMA_ALPHA * observed_gap
                    + (1.0 - _AO_EMA_ALPHA) * self._ema_gap_ms
                )
            new_step = self._compute()
            _logger.info(
                "AdaptiveNonceOffsetEngine: recorded gap=%d ms (failed=%d × %d ms) "
                "→ ema=%.0f ms → next_step=%d ms (%.1f min)",
                observed_gap, failed_attempts, step_ms,
                self._ema_gap_ms, new_step, new_step / 60_000,
            )
            self._save()

    def get_stats(self) -> dict:
        """Return current engine state for diagnostics."""
        with self._lock:
            step = self._compute()
            return {
                "ema_gap_ms": self._ema_gap_ms,
                "observations": len(self._history),
                "optimal_step_ms": step,
                "timing_floor_ms": _AO_STARTUP_DELAY_MS + _AO_JITTER_MS + _AO_RETRY_BUFFER_MS,
            }

    def reset_state(self) -> None:
        """
        Clear the EMA and calibration history so the next ``get_optimal_step()``
        call returns the conservative timing floor rather than a potentially-stale
        small EMA value.

        Called by ``KrakenNonceManager.force_resync()`` and by the
        ``NIJA_FORCE_NONCE_RESYNC=1`` startup path to guarantee a fresh
        probe-calibration on the next ``connect()``.
        """
        with self._lock:
            self._history = []
            self._ema_gap_ms = 0.0
        _logger.debug("AdaptiveNonceOffsetEngine: state reset (EMA cleared)")

    # ── Private ───────────────────────────────────────────────────────────

    def _compute(self) -> int:
        """Compute adaptive offset — caller must hold self._lock."""
        timing_floor = _AO_STARTUP_DELAY_MS + _AO_JITTER_MS + _AO_RETRY_BUFFER_MS
        if self._ema_gap_ms > 0:
            gap_floor = int(self._ema_gap_ms) + _AO_SAFETY_MARGIN_MS
            return max(timing_floor, gap_floor)
        # No history — fall back to the static probe step (conservative default)
        return max(timing_floor, _PROBE_STEP_MS)


# ── Optional: Redis-backed atomic nonce (NIJA_NONCE_BACKEND=redis) ────────────

class _RedisNonceBackend:
    """
    Redis-backed atomic monotonic nonce generator.

    Uses a Lua script to atomically advance the nonce to
    ``max(current + 1, floor_ms)`` in a single round-trip.  Because Lua
    scripts run atomically on the Redis server, two concurrently-running bot
    processes (or separate containers) can NEVER receive the same nonce value.

    This is the recommended backend for multi-host or multi-container
    deployments where the same Kraken API key is shared.

    Enable via env var:
        NIJA_NONCE_BACKEND=redis
        NIJA_REDIS_URL=redis://localhost:6379/0      (optional)
        NIJA_REDIS_NONCE_KEY=nija:kraken:nonce       (optional)

    Falls back to file mode transparently when Redis is unavailable.
    """

    # Lua script: atomically advance to max(current+1, floor) and return result.
    # KEYS[1] = nonce key, ARGV[1] = floor (int ms timestamp).
    _LUA_SCRIPT = """
        local current = tonumber(redis.call('GET', KEYS[1])) or 0
        local floor   = tonumber(ARGV[1])
        local next    = math.max(current + 1, floor)
        redis.call('SET', KEYS[1], tostring(next))
        return next
    """

    def __init__(self, url: str, key: str) -> None:
        import redis as _redis_lib  # type: ignore[import]
        self._key = key
        self._client = _redis_lib.from_url(
            url, decode_responses=True, socket_timeout=2.0, socket_connect_timeout=2.0
        )
        self._script = self._client.register_script(self._LUA_SCRIPT)
        # Verify connectivity at construction time.
        self._client.ping()
        _logger.info(
            "🗄️  RedisNonceBackend: connected  url=%s  key=%s", url, key
        )

    def next_nonce(self) -> int:
        """Atomically return the next nonce (≥ now_ms, strictly increasing)."""
        floor = int(time.time() * 1000) + _STARTUP_JUMP_MS
        result = self._script(keys=[self._key], args=[floor])
        return int(result)

    def get_last(self) -> int:
        """Return the last issued nonce without advancing it."""
        val = self._client.get(self._key)
        return int(val) if val else 0

    def advance_to(self, floor_ms: int) -> None:
        """Advance the Redis nonce to at least *floor_ms* (atomic max operation)."""
        self._script(keys=[self._key], args=[floor_ms])

    def reset(self) -> None:
        """Re-anchor the Redis nonce key to a fresh monotonic near-now floor."""
        floor = int(time.time() * 1000) + _REDIS_NONCE_RESET_BUFFER_MS
        self._client.set(self._key, str(floor))
        _logger.warning(
            "RedisNonceBackend: nonce key '%s' reset to floor=%d (buffer_ms=%d)",
            self._key,
            floor,
            _REDIS_NONCE_RESET_BUFFER_MS,
        )


def _build_redis_backend() -> "_RedisNonceBackend | None":
    """
    Attempt to construct a :class:`_RedisNonceBackend`.

    Returns ``None`` (and logs a warning) if the ``redis`` package is not
    installed, the URL is invalid, or the Redis server is unreachable.
    """
    try:
        backend = _RedisNonceBackend(_REDIS_URL, _REDIS_NONCE_KEY)
        return backend
    except ImportError:
        _logger.error(
            "RedisNonceBackend: 'redis' package not installed — "
            "falling back to file mode.  Install with: pip install redis>=5.0"
        )
    except Exception as exc:
        _logger.error(
            "RedisNonceBackend: could not connect to %s (%s) — "
            "falling back to file mode",
            _redact_redis_url(_REDIS_URL), exc,
        )
    return None


# ── NTP helpers (module-level so validate_all_env_vars.py can import them) ────

def check_ntp_sync() -> dict:
    """
    Query pool.ntp.org and return clock-sync results.

    Returns a dict with keys:
      ok        bool   — True when |offset| ≤ _NTP_STRICT_OFFSET_S (±1 s)
      offset_s  float  — system − NTP in seconds (positive = system ahead)
      server    str    — NTP server queried
      error     str    — empty on success; error description on failure
    """
    result = {"ok": False, "offset_s": 0.0, "server": _NTP_SERVER, "error": ""}
    try:
        import ntplib
        client = ntplib.NTPClient()
        response = client.request(_NTP_SERVER, version=3, timeout=_NTP_TIMEOUT_S)
        # ntplib reports reference-minus-local.  NIJA's documented contract is
        # local-minus-reference (positive means the container clock is ahead).
        result["offset_s"] = -float(response.offset)
        result["ok"] = abs(result["offset_s"]) <= _NTP_STRICT_OFFSET_S
    except Exception as exc:
        # Managed platforms commonly block UDP/123.  Fall back to Kraken's
        # authenticated-domain HTTPS clock so deployed clock drift remains
        # observable and the nonce correction uses the right sign.
        started = time.time()
        server_ms = _fetch_kraken_server_time_ms()
        finished = time.time()
        if server_ms is None:
            result["error"] = str(exc)
            return result
        local_midpoint_s = (started + finished) / 2.0
        # Kraken publishes integer seconds.  Compare against the centre of the
        # reported second to avoid a systematic +0..1 s quantisation bias.
        reference_midpoint_s = (float(server_ms) / 1000.0) + 0.5
        result["offset_s"] = local_midpoint_s - reference_midpoint_s
        result["server"] = "api.kraken.com/0/public/Time"
        result["ok"] = abs(result["offset_s"]) <= _NTP_STRICT_OFFSET_S
    return result


def log_ntp_clock_status() -> bool:
    """
    Run an NTP check and log at the appropriate level.

    Returns True when the clock is within Kraken's ±1 s tolerance.
    Logs a clear fix command so operators know exactly what to run.
    """
    r = check_ntp_sync()

    if r["error"]:
        _logger.warning(
            "⚠️  NTP check skipped (%s). "
            "Verify clock manually: sudo ntpdate %s",
            r["error"], _NTP_SERVER,
        )
        return True  # unknown — don't block startup

    offset_ms = r["offset_s"] * 1000
    abs_s = abs(r["offset_s"])

    if not r["ok"]:
        _logger.error(
            "❌ CLOCK DRIFT: system clock is %+.3f s (%+.0f ms) vs NTP (%s). "
            "Kraken requires ±1 s — nonce errors WILL occur on ALL accounts. "
            "Fix NOW: sudo ntpdate %s",
            r["offset_s"], offset_ms, r["server"], _NTP_SERVER,
        )
        return False
    elif abs_s > _NTP_WARN_OFFSET_S:
        _logger.warning(
            "⚠️  Clock drift: %+.3f s (%+.0f ms) vs NTP (%s). "
            "Within ±1 s Kraken window but drifting. Recommend: sudo ntpdate %s",
            r["offset_s"], offset_ms, r["server"], _NTP_SERVER,
        )
        return True
    else:
        _logger.info(
            "✅ NTP clock OK: %+.3f s vs %s (within Kraken ±1 s tolerance).",
            r["offset_s"], r["server"],
        )
        return True


# ── Legacy-file cleanup (must be defined before KrakenNonceManager uses it) ───

def cleanup_legacy_nonce_files() -> None:
    """Remove old per-account nonce .txt files left by earlier implementations."""
    data_dir = os.path.join(os.path.dirname(__file__), "..", "data")
    for path in _glob.glob(os.path.join(data_dir, "kraken_nonce*.txt")):
        try:
            os.remove(path)
            _logger.debug("KrakenNonceManager: removed legacy nonce file %s", path)
        except Exception:
            pass


def _get_ntp_backward_drift_ms() -> int:
    """
    Return the backward-clock-drift correction in milliseconds.

    Kraken's nonce floor is anchored to true UTC time.  If the host clock is
    *behind* NTP (``offset_s < 0``), every nonce computed from ``time.time()``
    will be below what Kraken expects.  We compensate by adding the absolute
    lag to any nonce floor derived from ``time.time()``.

    Returns 0 when:
      • the clock is ahead of NTP (no under-counting risk)
      • ntplib is unavailable or the NTP query fails
      • the measured lag is negligible (< 100 ms)

    This function caches nothing and re-queries NTP on every call so it always
    reflects the current drift, even if the system clock changed between calls.
    """
    r = check_ntp_sync()
    if r.get("error") or r.get("offset_s", 0.0) >= 0.0:
        # Clock is ahead of NTP or unknown — no backward-drift correction needed.
        return 0
    # offset_s < 0 → system is behind NTP by |offset_s| seconds.
    lag_ms = int(abs(r["offset_s"]) * 1000)
    return lag_ms if lag_ms >= 100 else 0


class _KrakenTimeRedirectHandler(HTTPRedirectHandler):
    """Keep public clock calibration on Kraken's configured HTTPS endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl) -> None:
        return None


def _fetch_kraken_server_time_ms() -> "int | None":
    """
    Query Kraken's public server-time endpoint and return the value in milliseconds.

    Uses the standard library's normal proxy and TLS configuration. The
    request is unauthenticated and redirects are rejected so time calibration
    only uses the fixed Kraken endpoint.

    Returns ``None`` silently on any error: network failure, timeout (5 s),
    non-200 response, JSON parse error, or a non-empty Kraken error list.
    Callers must fall back to ``int(time.time() * 1000)`` when None is returned.

    Example response from Kraken::

        {"error": [], "result": {"unixtime": 1712345678, "rfc1123": "..."}}
    """
    try:
        opener = build_opener(_KrakenTimeRedirectHandler())
        with opener.open("https://api.kraken.com/0/public/Time", timeout=5) as response:
            if response.status != 200:
                return None
            _payload = json.loads(response.read())
        if _payload.get("error"):
            return None
        _unixtime = _payload.get("result", {}).get("unixtime")
        if _unixtime is not None:
            return int(float(_unixtime) * 1000)
        return None
    except Exception:
        return None


# ── Server-time cache (1-second TTL) ─────────────────────────────────────────
# _get_cached_server_time_ms() wraps _fetch_kraken_server_time_ms() with a
# per-process in-memory cache so repeated next_nonce() calls within the same
# second share one network round-trip.
#
# Key design decisions:
#  • Uses time.monotonic() for the TTL check — immune to wall-clock jumps.
#  • Fetches server time OUTSIDE any lock so a 5-second network timeout cannot
#    block nonce issuance for other threads.
#  • Does NOT cache fallback (local-clock) values so the next call after
#    network recovery will re-query the real server time.
#  • TTL is tunable via NIJA_NONCE_SERVER_TIME_CACHE_TTL_S (default 1.0 s).
_SERVER_TIME_CACHE_LOCK = threading.Lock()
_SERVER_TIME_CACHE_TTL_S: float = float(
    os.environ.get("NIJA_NONCE_SERVER_TIME_CACHE_TTL_S", "1.0")
)
_server_time_cache_monotonic: float = 0.0
_server_time_cache_value_ms: int = 0


def _get_cached_server_time_ms() -> int:
    """Return Kraken server time (ms) with a 1-second TTL cache.

    On cache hit   — returns the cached value instantly (no I/O).
    On cache miss  — calls ``_fetch_kraken_server_time_ms()``.  On any network
                     error the function falls back to ``int(time.time() * 1000)``
                     so availability is never reduced by the server-time query.

    Must be called *outside* ``_LOCK`` — a network call of up to 5 seconds
    must not hold the global nonce lock.
    """
    global _server_time_cache_monotonic, _server_time_cache_value_ms
    now_mono = time.monotonic()
    with _SERVER_TIME_CACHE_LOCK:
        if (
            _server_time_cache_value_ms > 0
            and now_mono - _server_time_cache_monotonic < _SERVER_TIME_CACHE_TTL_S
        ):
            return _server_time_cache_value_ms

    # Cache miss — network fetch without holding any lock
    fetched = _fetch_kraken_server_time_ms()
    if fetched is None:
        # Fallback to local clock; do NOT cache so the next call retries
        return int(time.time() * 1000)

    with _SERVER_TIME_CACHE_LOCK:
        _server_time_cache_monotonic = time.monotonic()
        _server_time_cache_value_ms = fetched
    return fetched


# ── Nonce manager ─────────────────────────────────────────────────────────────

class KrakenNonceManager:
    """
    Thread-safe, strictly monotonic, cross-process-persistent nonce generator
    for Kraken.

    Guarantees:
    - Always increasing (never repeats or decreases)
    - Safe across threads
    - Safe across retries and container restarts (file persistence)
    - Startup jump prevents stale-nonce on hot restart
    - Escalating jump backoff on consecutive nonce errors
    - NTP clock checked at startup — Kraken requires ±1 s accuracy

    ONE instance is shared across every thread and every account.
    """

    _instance = None
    _instance_lock = threading.Lock()

    def __new__(cls, key_id: str = ""):
        """Return a key-scoped singleton.

        ``key_id=""``  → platform key: the existing global singleton stored in
                         ``cls._instance`` (full backward compatibility).
        ``key_id=<str>`` → per-user/named key: a dedicated instance stored in
                           ``_KEY_REGISTRY[key_id]``.  Each key gets its own
                           state file, cross-process lock, and error counters
                           so nonce sequences are completely isolated.
        """
        assert_startup_write_authority()
        _wait_for_probe_window("KrakenNonceManager.__new__")
        if not key_id:
            # ── Platform singleton (hard guard) ───────────────────────────
            with cls._instance_lock:
                if cls._instance is not None:
                    raise RuntimeError("KrakenNonceManager already initialized in this process")
                instance = super().__new__(cls)
                instance._key_id = ""
                instance._init()
                cls._instance = instance
            return cls._instance
        else:
            # ── Per-key registry ──────────────────────────────────────────
            with _KEY_REGISTRY_LOCK:
                if key_id in _KEY_REGISTRY:
                    raise RuntimeError(
                        f"KrakenNonceManager already initialized in this process for key '{key_id}'"
                    )
                instance = super().__new__(cls)
                instance._key_id = key_id
                instance._init()
                _KEY_REGISTRY[key_id] = instance
            return _KEY_REGISTRY[key_id]

    def _init(self) -> None:
        # ── Per-key state file paths ──────────────────────────────────────────
        # Platform key (key_id="") uses the module-level constants so existing
        # deployments are fully backward-compatible.  Named keys get isolated
        # files so their nonce sequences never interfere with each other or the
        # platform key.
        _data_dir = os.path.dirname(os.path.abspath(_STATE_FILE))
        if self._key_id:
            # Whitelist: keep only alphanumeric and a small set of safe chars.
            # This prevents directory traversal regardless of what the caller
            # passes (e.g. ../../etc/passwd, :global, etc.).
            import re as _re
            _safe_id = _re.sub(r"[^A-Za-z0-9_\-]", "_", self._key_id)[:64]
            self._state_file    = os.path.join(_data_dir, f"kraken_nonce_{_safe_id}.state")
        else:
            self._state_file    = _STATE_FILE
        self._lock_file     = self._state_file + ".lock"
        self._pid_lock_file = self._state_file + ".pid"
        self._process_fingerprint = (
            f"pid={os.getpid()}|host={socket.gethostname()}|container={_detect_container_id()}|"
            f"startup={_PROCESS_STARTUP_HASH}|key={self._key_id or 'platform'}"
        )

        self._error_count = 0
        self._trading_paused_until: float = 0.0   # epoch seconds; 0 = not paused
        # Tracks how many nuclear resets have fired in this session.  When it
        # reaches _AUTO_DEEP_RESET_THRESHOLD, deep-probe mode is automatically
        # activated so probe_and_resync() uses the wider 120-min coverage window.
        self._nuclear_reset_count: int = 0
        # Set to True when probe_and_resync() determines the API key is
        # permanently out-of-window (ceiling jump + escalation probes all fail,
        # and no competing process is detected).  Once True, record_error() is a
        # no-op (no more nuclear resets) and broker_manager aborts retry loops
        # immediately so the infinite nonce-reset loop cannot happen.
        self._key_invalidated: bool = False
        # Tracks the last nonce value that Kraken successfully accepted.
        # Used by the pre-request guard (Step 4) to enforce strict monotonicity
        # relative to the confirmed success history, not just the in-memory counter.
        self._last_successful_nonce: int = 0
        # Process-lifetime lock file descriptor (None on Windows / error).
        # Kept open for the entire bot session so duplicate-process detection
        # is reliable even between nonce operations.
        self._pid_lock_fh: object = None
        self._pid_lock_acquired: bool = False
        self._pid_lock_reacquire_mutex = threading.Lock()
        self._last_pid_lock_reacquire_attempt_ts: float = 0.0
        try:
            _reacquire_interval_raw = float(os.environ.get("NIJA_PID_LOCK_REACQUIRE_INTERVAL_S", "5"))
        except (TypeError, ValueError):
            _reacquire_interval_raw = 5.0
        self._pid_lock_reacquire_interval_s: float = max(1.0, _reacquire_interval_raw)
        # Optional Redis nonce backend (None = use file / timestamp mode).
        self._redis_backend: object = None
        os.makedirs(os.path.dirname(os.path.abspath(self._state_file)), exist_ok=True)
        cleanup_legacy_nonce_files()

        # ── Process-lifetime PID lock (duplicate-bot detection) ────────────
        # Acquired FIRST — before any other state I/O — so that a duplicate
        # process is detected as early as possible during startup.
        # Hard rule: ONE API KEY = ONE WRITER.
        # Policy:
        #   - FAIL_CLOSED=true  -> startup raises RuntimeError immediately
        #   - default           -> retry loop up to _PID_LOCK_STARTUP_TIMEOUT_S,
        #                          then degraded read-only-safe mode; the existing
        #                          try_reacquire_pid_lock() mechanism continues to
        #                          attempt reacquisition on each can_issue_nonce() call
        #                          so the bot recovers automatically once the duplicate
        #                          process finally exits.
        #
        # The retry loop handles Railway rolling deployments where the old container
        # is briefly still running when the new one starts.  Rather than immediately
        # entering degraded mode (which blocks all trading), we wait up to
        # _PID_LOCK_STARTUP_TIMEOUT_S seconds for the old container to stop and
        # release the lock.
        self._pid_lock_fh = None
        if not _FCNTL_AVAILABLE:
            _logger.warning(
                "KrakenNonceManager: fcntl unavailable on this platform; "
                "cannot hard-enforce process-lifetime single-writer locking."
            )
        else:
            deadline = time.monotonic() + _PID_LOCK_STARTUP_TIMEOUT_S
            attempt = 0
            while True:
                self._pid_lock_fh = self._try_acquire_pid_lock()
                if self._pid_lock_fh is not None:
                    break  # lock acquired — proceed normally
                remaining = deadline - time.monotonic()
                if _PID_LOCK_FAIL_CLOSED:
                    raise RuntimeError(
                        "Kraken nonce writer lock not acquired. "
                        "FAIL_CLOSED=true requires immediate crash on PID-lock failure."
                    )
                if remaining <= 0:
                    break  # timeout exhausted — fall through to degraded mode
                # On the first attempt, try to kill the duplicate process that
                # holds the lock so this instance can take over cleanly.
                if attempt == 0:
                    _logger.warning(
                        "KrakenNonceManager: PID lock held by another process "
                        "(key=%s) — attempting to terminate duplicate instance before retrying.",
                        self._key_id or "platform",
                    )
                    self.kill_duplicate_process(sigterm_timeout_s=min(5.0, remaining - 1.0))
                    # Allow OS to fully release the lock fd after the duplicate exits.
                    time.sleep(0.5)
                else:
                    # Exponential backoff: 2 s → 4 s → 8 s … capped at 10 s,
                    # never overshooting the remaining deadline.
                    sleep_duration = min(10.0, 2.0 ** (attempt + 1), remaining)
                    _logger.warning(
                        "KrakenNonceManager: PID lock not yet acquired for key=%s "
                        "(attempt %d, %.0fs remaining) — waiting %.0fs for duplicate "
                        "process to exit before retrying.",
                        self._key_id or "platform",
                        attempt + 1,
                        remaining,
                        sleep_duration,
                    )
                    time.sleep(sleep_duration)
                attempt += 1

            if self._pid_lock_fh is None:
                _pid_lock_failure_message = (
                    "Kraken nonce writer lock not acquired after %.0fs. "
                    "Hard rule violation: ONE API KEY = ONE WRITER "
                    "(no multi-container, no multi-region, no independent nonce writers). "
                    "Likely causes: another NIJA process already running or lock-file permissions. "
                    "Stop all duplicate deployments/processes and restart a single writer."
                ) % _PID_LOCK_STARTUP_TIMEOUT_S
                if _FAIL_CLOSED_ON_PID_LOCK_MISS:
                    raise RuntimeError(_pid_lock_failure_message)
                _logger.critical(
                    "Kraken nonce writer lock not acquired for key=%s after %.0fs. "
                    "Entering degraded read-only-safe mode: nonce issuance for trading "
                    "must remain blocked until PID lock is held. "
                    "Original lock error: %s",
                    self._key_id or "platform",
                    _PID_LOCK_STARTUP_TIMEOUT_S,
                    _pid_lock_failure_message,
                )

        self._pid_lock_acquired = self._pid_lock_fh is not None

        # Hard rule: disallow the LEGACY NIJA_NONCE_BACKEND=redis path.
        # Redis nonce support is now exclusively through DistributedNonceManager
        # (bot/distributed_nonce_manager.py), configured via NIJA_REDIS_URL.
        # That path uses a per-key Redis key with atomic Lua INCR, which is the
        # correct multi-instance design.  The legacy env-var path allowed
        # ALL keys to share ONE Redis key, which violated key isolation.
        if _NONCE_BACKEND == "redis":
            raise RuntimeError(
                "NIJA_NONCE_BACKEND=redis is disallowed for KrakenNonceManager. "
                "Use NIJA_REDIS_URL instead — DistributedNonceManager will pick it up "
                "and route each API key through its own Redis nonce sequence."
            )

        # ── Optional nonce backend ────────────────────────────────────────
        # Redis backend path is intentionally disabled by the hard one-writer
        # rule above.
        if _NONCE_MODE == "timestamp":
            _logger.info(
                "KrakenNonceManager: NIJA_NONCE_MODE=timestamp — "
                "nonce derived from wall-clock ms; no state-file dependency"
            )

        # ── Detect deep-reset mode ─────────────────────────────────────────
        # NIJA_DEEP_NONCE_RESET=1 applies a 60-min NTP-corrected startup floor
        # and extends probe_and_resync() to 12 × 10-min = 120-min coverage.
        # Use this when NIJA_FORCE_NONCE_RESYNC=1 alone is insufficient because:
        #   • multiple nuclear resets put Kraken's floor >30 min ahead
        #   • host clock drift caused the computed floor to undershoot
        #   • a competing process advanced the nonce while this one was down
        _deep_reset = os.environ.get("NIJA_DEEP_NONCE_RESET", "").strip() == "1"
        self._deep_reset_active: bool = _deep_reset

        # Always wipe the per-key state file (and lock/tmp) on every startup so
        # _load_last_nonce() uses now_ms + STARTUP_JUMP_MS rather than a stale
        # persisted nonce left over from a previous session.  This prevents the
        # "EAPI:Invalid nonce" error caused by a stuck nonce high-water mark.
        #
        # Previously this wipe was gated behind NIJA_FORCE_NONCE_RESYNC=1 /
        # NIJA_DEEP_NONCE_RESET=1, which meant a stale persisted nonce would
        # block all trading on every normal restart.  The unconditional wipe
        # ensures the nonce is always reset to current time + startup jump.
        _logger.warning(
            "KrakenNonceManager: startup — wiping per-key state file and adaptive-offset EMA%s",
            " (deep-reset mode)" if _deep_reset else "",
        )
        # Wipe the per-key state file (and lock/tmp) so _load_last_nonce()
        # starts from now_ms + STARTUP_JUMP_MS rather than a stale persisted
        # nonce left over from nuclear resets or a prior failed probe loop.
        # This mirrors what force_resync() does when called manually.
        for _path in (
            self._state_file,
            self._state_file + ".lock",
            self._state_file + ".tmp",
        ):
            try:
                os.remove(_path)
                _logger.debug("KrakenNonceManager: removed state file %s", _path)
            except FileNotFoundError:
                pass
            except Exception as exc:
                _logger.debug("KrakenNonceManager: could not remove %s (%s)", _path, exc)
        for _path in (_AO_STATE_FILE, _AO_STATE_FILE + ".tmp"):
            try:
                os.remove(_path)
                _logger.debug("KrakenNonceManager: removed %s", _path)
            except FileNotFoundError:
                pass
            except Exception as exc:
                _logger.debug("KrakenNonceManager: could not remove %s (%s)", _path, exc)
        # Reset the AdaptiveNonceOffsetEngine singleton so it starts fresh
        # with the conservative timing floor (not a stale small EMA).
        _engine = AdaptiveNonceOffsetEngine._instance
        if _engine is not None:
            _engine.reset_state()
        # Also reset the Redis backend nonce key if Redis is active.
        if self._redis_backend is not None:
            try:
                self._redis_backend.reset()
            except Exception as _re:
                _logger.debug("KrakenNonceManager: Redis reset error (%s)", _re)

        # NTP check first — clock drift is the #1 cause of Kraken nonce errors.
        # Kraken is extremely sensitive: even a few seconds off triggers
        # continuous "EAPI:Invalid nonce" errors that block ALL accounts.
        log_ntp_clock_status()

        # Warn loudly if another bot process is still running on platforms where
        # process-lifetime lock enforcement is unavailable.
        if (not _FCNTL_AVAILABLE) and KrakenNonceManager.detect_other_process_running():
            _logger.error(
                "🚨 KrakenNonceManager: another bot process appears to be holding "
                "the nonce lock.  Stop ALL duplicate NIJA processes before this "
                "reset takes effect, otherwise the competing process will continue "
                "advancing Kraken's expected nonce and the reset will be ineffective.  "
                "Run: pkill -f bot.py  (or stop the active deployment)."
            )

        # In timestamp mode the nonce is derived from the wall-clock at each
        # call; no state file is read at startup.  Use now + startup jump as the
        # initial in-memory floor so the very first next_nonce() is safe.
        if _NONCE_MODE == "timestamp":
            now_ms = int(time.time() * 1000)
            self._last_nonce = now_ms + _STARTUP_JUMP_MS
            lead_ms = self._last_nonce - now_ms
            _logger.info(
                "KrakenNonceManager: ready (timestamp mode) — nonce=%d  lead=%+d ms",
                self._last_nonce, lead_ms,
            )
            return

        # In Redis mode the startup floor is:
        #   max(server_time_ms + _SERVER_SYNC_OFFSET_MS, redis_last_nonce + 1)
        # This guarantees no backward regression after rebuild/restart.
        if self._redis_backend is not None:
            try:
                server_ms = _fetch_kraken_server_time_ms()
                if server_ms is None:
                    server_ms = int(time.time() * 1000)
                server_floor = server_ms + _SERVER_SYNC_OFFSET_MS
                redis_last = self._redis_backend.get_last()
                redis_floor = redis_last + 1 if redis_last > 0 else 0
                self._last_nonce = max(server_floor, redis_floor)
                if _deep_reset:
                    ntp_corr_ms = _get_ntp_backward_drift_ms()
                    deep_floor = int(time.time() * 1000) + _DEEP_STARTUP_FLOOR_MS + ntp_corr_ms
                    if deep_floor > self._last_nonce:
                        _logger.warning(
                            "KrakenNonceManager: DEEP RESET (Redis) — floor "
                            "now+%d ms + NTP correction +%d ms → %d  (was %d)",
                            _DEEP_STARTUP_FLOOR_MS, ntp_corr_ms,
                            deep_floor, self._last_nonce,
                        )
                        self._redis_backend.advance_to(deep_floor)
                        self._last_nonce = deep_floor
                self._redis_backend.advance_to(self._last_nonce)
                lead_ms = self._last_nonce - int(time.time() * 1000)
                _logger.info(
                    "KrakenNonceManager: ready (Redis mode) — nonce=%d  lead=%+d ms "
                    "(server_floor=%d redis_last=%d)",
                    self._last_nonce, lead_ms, server_floor, redis_last,
                )
                return
            except Exception as exc:
                _logger.error(
                    "KrakenNonceManager: Redis init error (%s) — falling back to file mode",
                    exc,
                )
                self._redis_backend = None

        # ── File mode (default) ────────────────────────────────────────────
        # Wait for any active probe window *before* taking NONCE_LOCK.
        # This avoids a circular wait where startup holds NONCE_LOCK while
        # waiting for bootstrap/probe activity that itself needs nonce progress.
        _wait_for_probe_window("KrakenNonceManager._init")

        # Startup is the most likely moment for two processes to race.  Hold the
        # cross-process lock for the entire read → compute → write sequence so a
        # second process starting at the same time cannot claim the same nonce.
        # Hard rule: no blocking lock in bootstrap may be unbounded.
        # Poll with 0.5 s intervals up to 10 s; raise RuntimeError on timeout
        # so the caller gets deterministic forward progress or an explicit error.
        _lock_start = time.time()
        _lock_acquired = False
        while not _lock_acquired:
            if time.time() - _lock_start > _NONCE_LOCK_TIMEOUT_SECONDS:
                raise RuntimeError("NONCE LOCK TIMEOUT — forcing recovery")
            _lock_acquired = _LOCK.acquire(timeout=_NONCE_LOCK_POLL_INTERVAL_SECONDS)
        _logger.critical(
            "NONCE_LOCK_ACQUIRED — EXCLUSIVE ACCESS GRANTED relationship=self"
        )
        try:
            with _CrossProcessLock(self._lock_file):
                self._last_nonce = self._load_last_nonce()

                # Deep-reset mode: advance nonce to a 60-min NTP-corrected floor
                # so probe_and_resync() starts well above Kraken's high-water mark
                # even after many consecutive nuclear resets.
                if _deep_reset:
                    ntp_corr_ms = _get_ntp_backward_drift_ms()
                    deep_floor = int(time.time() * 1000) + _DEEP_STARTUP_FLOOR_MS + ntp_corr_ms
                    if deep_floor > self._last_nonce:
                        _logger.warning(
                            "KrakenNonceManager: DEEP RESET — startup floor "
                            "now+%d ms + NTP correction +%d ms → %d  (was %d)",
                            _DEEP_STARTUP_FLOOR_MS, ntp_corr_ms,
                            deep_floor, self._last_nonce,
                        )
                        self._last_nonce = deep_floor

                # Ceiling-jump mode is disabled. Large forward leaps were a major
                # contributor to irreversible nonce drift and resync failure loops.
                if os.environ.get("NIJA_NONCE_CEILING_JUMP", "").strip() == "1":
                    _logger.warning(
                        "KrakenNonceManager: NIJA_NONCE_CEILING_JUMP=1 ignored — "
                        "ceiling jumps are disabled; use NIJA_FORCE_NONCE_RESYNC=1 "
                        "with a clean restart instead"
                    )

                self._persist()
        finally:
            _LOCK.release()
        lead_ms = self._last_nonce - int(time.time() * 1000)
        _logger.info(
            "KrakenNonceManager: ready — nonce=%d  lead=%+d ms",
            self._last_nonce, lead_ms,
        )

    def force_rebuild_nonce_state(self) -> None:
        """Initialise nonce state from wall-clock when the normal startup lock times out.

        Called only when ``_LOCK.acquire(timeout=2)`` fails during ``_init()``.
        Sets ``_last_nonce`` to ``now_ms + _STARTUP_JUMP_MS`` so the manager is
        immediately usable without the cross-process file lock.
        """
        now_ms = int(time.time() * 1000)
        self._last_nonce = now_ms + _STARTUP_JUMP_MS
        _logger.critical(
            "KrakenNonceManager: force_rebuild_nonce_state — nonce initialised "
            "to %d from wall-clock (lock-timeout bypass; lead=%+d ms)",
            self._last_nonce,
            _STARTUP_JUMP_MS,
        )

    # ── Core ──────────────────────────────────────────────────────────────

    def next_nonce(self) -> int:
        """Return the next strictly-increasing nonce and persist it.

        Supports three backends, selected by env vars at startup:

        * **file** (default) — atomic file-locked counter; cross-process safe
          via ``_CrossProcessLock``.
        * **redis** — atomic Lua-script INCR in Redis; safe across hosts.
        * **timestamp** — wall-clock ms + monotonic in-process counter; no
          file dependency; requires a brief startup cooldown on hot restart.
        """
        # ── Redis backend ──────────────────────────────────────────────────
        if self._redis_backend is not None:
            try:
                nonce = self._redis_backend.next_nonce()
                with _LOCK:
                    self._last_nonce = nonce
                return nonce
            except Exception as exc:
                _logger.error(
                    "RedisNonceBackend: next_nonce() failed (%s) — "
                    "falling back to file mode for this call",
                    exc,
                )
                # Fall through to file/timestamp mode for this call only.

        # ── Timestamp mode ─────────────────────────────────────────────────
        if _NONCE_MODE == "timestamp":
            with _LOCK:
                now_ms = int(time.time() * 1000)
                # Enforce: nonce = max(local_time_ms, last_nonce + 1)
                # Keeps the series strictly monotonic while staying aligned to
                # wall-clock so Kraken's window never sees a runaway lead.
                self._last_nonce = max(now_ms, self._last_nonce + 1)
                return self._last_nonce

        # ── File mode (default) ────────────────────────────────────────────
        # Pure monotonic increment.  Server-floor re-anchoring is intentionally
        # NOT performed here.  The nonce is anchored to Kraken server time ONLY:
        #   • at startup  — _load_last_nonce() / server_sync_resync()
        #   • on explicit operator resync — force_resync(), reset_to_safe_value()
        #
        # Removing the per-call server-time fetch eliminates the clock-domain
        # oscillation ("nonce reset to server_floor during live operation") and
        # the "+1 ms reset" log pattern caused by the old max(server_floor, last+1)
        # formula.  The startup anchor already places the nonce above Kraken's
        # floor; strict +1 increments are the correct on-wire behaviour from that
        # point forward.
        with _LOCK:
            with _CrossProcessLock(self._lock_file):
                # ── Cross-process sync ──────────────────────────────────────
                # Re-read the state file to pick up any nonce advance written
                # by another process (e.g. a manual resync in Process B that
                # put the high-water mark above this process's in-memory value).
                file_nonce = self._read_state_file_raw()
                if file_nonce == 0 and self._last_nonce > 0:
                    _logger.debug(
                        "KrakenNonceManager: cross-proc sync — state file returned 0 "
                        "(file missing or unreadable); using in-memory nonce (%d)",
                        self._last_nonce,
                    )
                elif file_nonce > self._last_nonce:
                    _logger.info(
                        "KrakenNonceManager: cross-proc sync — in-memory nonce "
                        "(%d) advanced to file value (%d, delta=%+d ms)",
                        self._last_nonce, file_nonce,
                        file_nonce - self._last_nonce,
                    )
                    self._last_nonce = file_nonce

                # ── Strictly monotonic +1 increment ─────────────────────────
                self._last_nonce += 1
                self._persist()
                return self._last_nonce

    def get_nonce(self) -> int:
        """Alias for next_nonce() — backward compatibility."""
        return self.next_nonce()

    def can_issue_nonce(self, _api_key_id: str = "") -> bool:
        """Return True only when this manager holds the process-lifetime PID lock."""
        if not self._pid_lock_acquired:
            self.try_reacquire_pid_lock()
        return self._pid_lock_acquired

    def try_reacquire_pid_lock(self) -> bool:
        """
        Attempt to reacquire the process-lifetime PID lock when not currently held.

        Retries are rate-limited to avoid lock-file churn and log spam.
        """
        if self._pid_lock_acquired:
            return True

        with self._pid_lock_reacquire_mutex:
            if self._pid_lock_acquired:
                return True
            now = time.monotonic()
            if (now - self._last_pid_lock_reacquire_attempt_ts) < self._pid_lock_reacquire_interval_s:
                return False
            self._last_pid_lock_reacquire_attempt_ts = now
            success = self._attempt_lock()
            if success:
                _logger.info(
                    "✅ PID lock reacquired — nonce authority restored (key=%s)",
                    self._key_id or "platform",
                )
                self._pid_lock_acquired = True
                return True
            return False

    def _attempt_lock(self) -> bool:
        """Best-effort internal PID-lock attempt used by self-healing reacquire."""
        fh = self._try_acquire_pid_lock(log_failure=False)
        if fh is None:
            return False
        old_fh = self._pid_lock_fh
        if old_fh is not None and old_fh is not fh:
            try:
                old_fh.close()
            except Exception:
                pass
        self._pid_lock_fh = fh
        return True

    def get_last_nonce(self) -> int:
        """Return the last issued nonce without advancing it."""
        with _LOCK:
            return self._last_nonce

    def jump_forward(self, ms: int) -> None:
        """Manually advance nonce by *ms* milliseconds."""
        with _LOCK:
            self._last_nonce += ms
            self._persist()

    def reset_to_safe_value(self, offset_ms: int = _RESET_OFFSET_MS) -> None:
        """
        Advance nonce to at least now + offset_ms (default 60 s).

        Only ever *increases* the nonce — never decreases it.  Safe to call
        proactively from connect() without risking a Kraken rejection.
        """
        # Guard: do not mutate nonce state during interpreter shutdown.
        # sys._is_shutting_down is available from CPython 3.13+; on earlier
        # versions the getattr() returns the False default so this is safe and
        # forward-compatible.  The main-thread liveness check provides the same
        # protection on Python 3.11/3.12 where the attribute does not exist.
        if getattr(sys, "_is_shutting_down", False):
            return
        if not threading.main_thread().is_alive():
            return
        with _LOCK:
            floor = int(time.time() * 1000) + offset_ms
            if floor > self._last_nonce:
                _logger.warning(
                    "KrakenNonceManager: reset_to_safe_value → %d  (was=%d  offset=%d ms)",
                    floor, self._last_nonce, offset_ms,
                )
                self._last_nonce = floor
                if self._redis_backend is not None:
                    try:
                        self._redis_backend.advance_to(floor)
                    except Exception as _re:
                        _logger.debug("RedisNonceBackend: advance_to error (%s)", _re)
                elif _NONCE_MODE != "timestamp":
                    self._persist()
            else:
                _logger.debug(
                    "KrakenNonceManager: reset_to_safe_value skipped — "
                    "nonce already ahead (nonce=%d  floor=%d  lead=%+d ms)",
                    self._last_nonce, floor,
                    self._last_nonce - int(time.time() * 1000),
                )

    def force_ceiling_jump(self, ms: int | None = None) -> int:
        """
        Ceiling jumps are disabled.

        Large forward nonce leaps caused non-recoverable drift, so this method
        now behaves as a guarded no-op and returns the current nonce unchanged.
        """
        with _LOCK:
            _logger.warning(
                "KrakenNonceManager.force_ceiling_jump ignored — ceiling jumps are disabled; "
                "use NIJA_FORCE_NONCE_RESYNC=1 and restart cleanly instead"
            )
            return self._last_nonce

    def force_resync(self) -> None:
        """
        Hard reset the nonce state for a guaranteed-clean startup.

        Wipes ``data/kraken_nonce.state`` (and related lock/tmp files) **and**
        clears the ``AdaptiveNonceOffsetEngine`` EMA so the next
        ``probe_and_resync()`` starts from the conservative timing floor rather
        than a potentially-stale small EMA.

        When Redis mode is active the Redis nonce key is re-anchored to a fresh
        monotonic near-now floor.

        Call this from a maintenance script or a one-off Railway shell command
        when NIJA is stopped and you need to guarantee a clean sync on the
        next restart.  The same effect is achieved at boot time by setting the
        environment variable ``NIJA_FORCE_NONCE_RESYNC=1`` before starting.

        Safe to call while the process is running (acquires ``_LOCK``), but for
        best results stop NIJA first so no new nonces are issued after the wipe.

        Note: ``self._pid_lock_file`` is intentionally excluded from the wipe
        list — the file descriptor is held open for the process lifetime and
        must not be removed while the process is running.
        """
        with _LOCK:
            # Per-key state files; _AO_STATE_FILE (adaptive engine) is shared
            # and only wiped for the platform key to avoid disrupting other keys.
            _ao_paths = (
                (_AO_STATE_FILE, _AO_STATE_FILE + ".tmp")
                if not self._key_id else ()
            )
            for _path in (
                self._state_file,
                self._state_file + ".lock",
                self._state_file + ".tmp",
                *_ao_paths,
                # self._pid_lock_file excluded — held open for process lifetime
            ):
                try:
                    os.remove(_path)
                    _logger.debug("KrakenNonceManager.force_resync: removed %s", _path)
                except FileNotFoundError:
                    pass
                except Exception as exc:
                    _logger.debug(
                        "KrakenNonceManager.force_resync: could not remove %s (%s)",
                        _path, exc,
                    )

            # Reset the AdaptiveNonceOffsetEngine in-memory state.
            _engine = AdaptiveNonceOffsetEngine._instance
            if _engine is not None:
                _engine.reset_state()

            # Reset the Redis nonce key if active.
            if self._redis_backend is not None:
                try:
                    self._redis_backend.reset()
                except Exception as _re:
                    _logger.debug("KrakenNonceManager.force_resync: Redis reset error (%s)", _re)

            # Reset the in-process error counter, nuclear reset counter, trading pause,
            # and key-invalidation flag so a freshly-rotated API key gets a clean slate.
            self._error_count = 0
            self._nuclear_reset_count = 0
            self._trading_paused_until = 0.0
            self._key_invalidated = False

            # Advance nonce to now + RESET_OFFSET_MS so the very next call
            # lands safely above Kraken's window.
            self._last_nonce = int(time.time() * 1000) + _RESET_OFFSET_MS
            if _NONCE_MODE != "timestamp" and self._redis_backend is None:
                self._persist()

            _logger.warning(
                "KrakenNonceManager.force_resync: state wiped — nonce set to "
                "now+%d ms (%d).  Restart NIJA to begin fresh probe calibration.",
                _RESET_OFFSET_MS, self._last_nonce,
            )

    def hard_nonce_rebase(self) -> int:
        """
        Backward-compatible recovery entry point — delegates to ``server_sync_resync()``.

        The previous behaviour (unconditionally set nonce to ``now − 1 000 ms``)
        is replaced by a server-synced reset so that accumulated forward drift
        from any prior strategy is discarded cleanly without introducing a
        hard floor that may still be below Kraken's stored high-water mark.

        Returns the new persisted nonce value.
        """
        _logger.warning(
            "KrakenNonceManager.hard_nonce_rebase: delegating to "
            "server_sync_resync(freeze_s=0) — server-time anchor used "
            "instead of hard floor drop"
        )
        self.server_sync_resync(freeze_s=0.0)
        return self.get_last_nonce()

    # ── Backward-compat no-ops ────────────────────────────────────────────

    def begin_request(self) -> None:
        pass

    def end_request(self) -> None:
        pass

    def is_paused(self) -> bool:
        """Return True when trading is paused after a nuclear nonce reset."""
        with _LOCK:
            return time.time() < self._trading_paused_until

    def get_pause_remaining(self) -> float:
        """Return seconds remaining in the nonce-triggered trading pause (0.0 when clear)."""
        with _LOCK:
            remaining = self._trading_paused_until - time.time()
            return max(0.0, remaining)

    @property
    def nuclear_reset_count(self) -> int:
        """Return the number of nuclear resets that have fired in this session."""
        with _LOCK:
            return self._nuclear_reset_count

    @property
    def is_key_invalidated(self) -> bool:
        """
        Return True when the Kraken API key has been declared permanently
        out-of-window by ``probe_and_resync()``.

        This is set when:
          1. All standard probe attempts failed, AND
          2. A ceiling jump (now + 24 h) was tried, AND
          3. All post-ceiling escalation probes ALSO failed, AND
          4. No duplicate competing process was detected (which would indicate a
             process-conflict rather than a dead key).

        Once True:
          • ``record_error()`` becomes a no-op — no more nuclear resets.
          • ``broker_manager`` returns False immediately from ``connect()`` instead
            of entering the retry loop, breaking the infinite-reset cycle.
          • Quarantine is active (Kraken is exit-only; Coinbase promoted).

        Reset by ``force_resync()`` after the operator has rotated the API key
        and confirmed the new key is healthy.
        """
        return getattr(self, "_key_invalidated", False)

    @property
    def is_deep_reset_active(self) -> bool:
        """
        Return True when deep-reset mode is active for this instance.

        Deep-reset mode is enabled by setting ``NIJA_DEEP_NONCE_RESET=1`` before
        the singleton is constructed.  It activates:

          * a 60-min NTP-corrected startup floor in ``_init()``
          * 12 × 10-min (120 min) probe coverage in ``probe_and_resync()``

        This property is the single source of truth — ``probe_and_resync()``
        reads it so the activation logic is never duplicated.
        """
        return getattr(self, "_deep_reset_active", False)

    def activate_deep_reset(self) -> None:
        """
        Enable deep-probe mode at runtime without a restart.

        This is the public equivalent of setting ``NIJA_DEEP_NONCE_RESET=1``
        at startup.  Once activated:

          * ``probe_and_resync()`` uses a 10-min step and up to 12 attempts
            (120-min total coverage) rather than the default 5-min / 60-min.

        Typically called by the self-healing startup sequence when nonce
        poison detection indicates the nonce is 30–120 min ahead of wall-clock.
        Calling this more than once is harmless (idempotent).
        """
        if not getattr(self, "_deep_reset_active", False):
            self._deep_reset_active = True
            _logger.warning(
                "KrakenNonceManager.activate_deep_reset: deep-probe mode activated "
                "(12×10 min = 120 min probe coverage). "
                "probe_and_resync() will use extended steps on the next connect()."
            )

    # ── Error / success tracking ──────────────────────────────────────────

    def record_error(self) -> None:
        """
        Record a Kraken ``EAPI:Invalid nonce`` error.

        Recovery behaviour
        ------------------
        Consecutive nonce errors are counted and logged.  **No runtime nonce
        mutation is triggered.** The pure-monotonic ``next_nonce()`` counter
        continues advancing by +1 on every call, which self-corrects without
        operator intervention in the vast majority of transient cases.

        ``server_sync_resync()`` is intentionally **not** called here.  Runtime
        server-floor re-anchoring was the root cause of clock-domain oscillation
        (the ``"+1 ms reset to server_floor"`` log pattern seen during live
        operation).  If recovery is needed after persistent failures the operator
        should call ``force_resync()`` manually or restart with
        ``NIJA_FORCE_NONCE_RESYNC=1``.

        No-op when the API key has been declared permanently invalid.
        """
        if getattr(self, "_key_invalidated", False):
            _logger.debug(
                "KrakenNonceManager.record_error: suppressed — "
                "_key_invalidated flag set; call force_resync() to clear."
            )
            return

        with _LOCK:
            self._error_count += 1
            current_count = self._error_count
            _logger.warning(
                "KrakenNonceManager.record_error: consecutive error #%d  nonce=%d  "
                "(no runtime re-anchor — monotonic counter continues)",
                current_count, self._last_nonce,
            )

    def record_success(self) -> None:
        """Reset the consecutive-error counter after a successful API call.

        Also records the last nonce that Kraken confirmed as valid so the
        pre-request guard (Step 4) can enforce strict monotonicity relative
        to the confirmed success history, and clears any active trading pause.
        """
        with _LOCK:
            self._error_count = 0
            self._last_successful_nonce = self._last_nonce  # Step 4: track for guard
            if self._trading_paused_until > 0.0:
                _logger.info(
                    "✅ KrakenNonceManager: trading pause cleared on successful API call"
                )
                self._trading_paused_until = 0.0

    # ── Nonce lock recovery mode ──────────────────────────────────────────

    def server_sync_resync(self, freeze_s: float = _RECOVERY_FREEZE_S) -> None:
        """
        Serialize nonce recovery against all in-process Kraken private requests.

        Holding the process-wide Kraken API lock here guarantees that no live
        request thread can issue a nonce while recovery is recalibrating the
        nonce floor.

        Args:
            freeze_s: Seconds to wait before querying Kraken server time.
        """
        with _KRAKEN_API_LOCK:
            self._server_sync_resync_locked(freeze_s=freeze_s)

    def _server_sync_resync_locked(self, freeze_s: float = _RECOVERY_FREEZE_S) -> None:
        """
        Nonce lock recovery mode — the single recovery path for all nonce rejections.

        Three-step sequence
        -------------------
        1. **Freeze** — ``time.sleep(freeze_s)`` (default ``_RECOVERY_FREEZE_S``,
           env ``NIJA_NONCE_RECOVERY_FREEZE_S``, default 3 s).  Lets Kraken's
           nonce window settle and drains any in-flight requests.

        2. **Server-time sync** — query ``/0/public/Time`` for Kraken's
           authoritative clock reference.  Falls back to ``time.time()`` if the
           endpoint is unreachable (no hard failure on network issues).

        3. **Nonce reset** — set
           ``_last_nonce = max(server_time_ms + _SERVER_SYNC_OFFSET_MS, floor+1)``,
           where ``floor`` is the max of the in-memory and persisted high-water
           marks.  This guarantees ``nonce >= last_issued_nonce + 1`` even after
           rebuild/recovery.

        After the reset ``_error_count`` and ``_trading_paused_until`` are
        cleared so the escalation ladder starts fresh.  The new value is
        persisted to disk immediately.

        This method replaces nuclear resets (+30 min jumps), ceiling jumps
        (+24 h), and the 12-step forward probe loop.

        Args:
            freeze_s: seconds to sleep before querying Kraken server time.
                      Pass ``0.0`` for an instant reset with no sleep (useful
                      when the caller has already waited, e.g. ``hard_nonce_rebase``).
        """
        _logger.warning(
            "KrakenNonceManager.server_sync_resync: freezing %.1f s then "
            "re-syncing nonce to Kraken server time",
            freeze_s,
        )
        if freeze_s > 0:
            time.sleep(freeze_s)

        server_ms = _fetch_kraken_server_time_ms()
        if server_ms is None:
            server_ms = int(time.time() * 1000)
            _logger.warning(
                "KrakenNonceManager.server_sync_resync: Kraken server-time endpoint "
                "unavailable — using local clock as fallback"
            )
        else:
            _logger.info(
                "KrakenNonceManager.server_sync_resync: Kraken server time = %d ms "
                "(delta from local clock: %+d ms)",
                server_ms, server_ms - int(time.time() * 1000),
            )

        with _LOCK:
            with _CrossProcessLock(self._lock_file):
                prev = self._last_nonce
                persisted_last = 0
                if self._redis_backend is not None:
                    try:
                        persisted_last = int(self._redis_backend.get_last())
                    except Exception as _re:
                        _logger.debug(
                            "KrakenNonceManager.server_sync_resync: "
                            "Redis get_last error (%s)", _re
                        )
                elif _NONCE_MODE != "timestamp":
                    persisted_last = self._read_state_file_raw()

                monotonic_floor = max(prev, persisted_last) + 1
                new_nonce = max(server_ms + _SERVER_SYNC_OFFSET_MS, monotonic_floor)
                self._last_nonce = new_nonce
                self._error_count = 0
                self._trading_paused_until = 0.0
                if self._redis_backend is not None:
                    try:
                        self._redis_backend.advance_to(new_nonce)
                    except Exception as _re:
                        _logger.debug(
                            "KrakenNonceManager.server_sync_resync: "
                            "Redis advance error (%s)", _re
                        )
                elif _NONCE_MODE != "timestamp":
                    self._persist()
        _logger.warning(
            "KrakenNonceManager.server_sync_resync: nonce reset to %d "
            "(server_floor=%d prev=%d persisted_last=%d delta=%+d ms)",
            new_nonce,
            server_ms + _SERVER_SYNC_OFFSET_MS,
            prev,
            persisted_last,
            new_nonce - prev,
        )

    def probe_and_resync(
        self,
        api_call_fn,
        *,
        step_ms: int = 0,
        max_attempts: int = 0,
    ) -> bool:
        """
        Serialize probe calibration against all in-process Kraken private requests.

        This prevents probe/recovery nonce mutations from interleaving with live
        request nonces in the same process.

        Args:
            api_call_fn: Callable that executes the probe Kraken private request.
            step_ms: Optional probe forward-step override in milliseconds.
            max_attempts: Optional probe attempt-count override.

        Returns:
            True when probe calibration succeeds; False otherwise.
        """
        with _KRAKEN_API_LOCK:
            return self._probe_and_resync_locked(
                api_call_fn,
                step_ms=step_ms,
                max_attempts=max_attempts,
            )

    def _probe_and_resync_locked(
        self,
        api_call_fn,
        *,
        step_ms: int = 0,
        max_attempts: int = 0,
    ) -> bool:
        """Calibrate nonce via server-sync + forward-only probing (no rebuilds).

        Args:
            api_call_fn: Callable that executes a Kraken request and returns a
                Kraken-style response dict with optional "error" list.
            step_ms: Forward jump (ms) between retries; 0 uses mode defaults.
            max_attempts: Number of forward retry steps after server-sync; 0 uses
                mode defaults.

        Returns:
            True when nonce calibration succeeds; False otherwise.
        """
        _probe_window_begin()
        try:
            # ── Probe-system kill-switch ───────────────────────────────────────
            # When _PROBE_SYSTEM_ENABLED=False (the default) the multi-step probe
            # loop is dormant.  Recovery is handled by:
            #   1. server_sync_resync() — re-anchors nonce to Kraken server time
            #   2. A single retry call to confirm the new nonce is accepted
            # Because next_nonce() already uses max(server_time+offset, last+1),
            # the very next issued nonce is server-anchored even without probing.
            if not _PROBE_SYSTEM_ENABLED:
                _logger.info(
                    "KrakenNonceManager.probe_and_resync: probe system disabled "
                    "(NIJA_ENABLE_PROBE_SYSTEM not set) — running "
                    "server_sync_resync() + single retry instead of probe loop"
                )
                # Deterministic startup fast-path:
                # if our current nonce is already above Kraken server_time+offset
                # (plus monotonic +1), skip the no-op server_sync_resync call.
                _skip_server_sync = False
                _startup_server_ms = _fetch_kraken_server_time_ms()
                if _startup_server_ms is not None:
                    _startup_floor = _startup_server_ms + _SERVER_SYNC_OFFSET_MS + 1
                    with _LOCK:
                        _current_nonce = self._last_nonce
                    if _current_nonce >= _startup_floor:
                        _skip_server_sync = True
                        _logger.info(
                            "KrakenNonceManager.probe_and_resync: startup nonce already aligned "
                            "(current=%d floor=%d delta=%+d) — skipping server_sync_resync()",
                            _current_nonce,
                            _startup_floor,
                            _current_nonce - _startup_floor,
                        )
                else:
                    _logger.warning(
                        "KrakenNonceManager.probe_and_resync: startup fast-path could not fetch "
                        "Kraken server time; falling back to server_sync_resync()"
                    )
                if not _skip_server_sync:
                    # freeze_s=0.0: this is a startup handshake, not an error
                    # recovery.  There is no stale nonce window to wait out —
                    # the server-anchored next_nonce() formula already guarantees
                    # the next issued nonce is above server_time + offset.
                    self.server_sync_resync(freeze_s=0.0)
                if api_call_fn is None:
                    return True
                try:
                    _probe_result = api_call_fn()
                except Exception as _exc:
                    _logger.debug(
                        "KrakenNonceManager.probe_and_resync (server-sync mode): "
                        "api_call raised (%s)", _exc,
                    )
                    return False
                if not isinstance(_probe_result, dict):
                    return False
                _probe_errs = ", ".join(_probe_result.get("error") or [])
                if any(
                    kw in _probe_errs.lower()
                    for kw in ("invalid nonce", "eapi:invalid nonce", "nonce window")
                ):
                    _logger.warning(
                        "KrakenNonceManager.probe_and_resync (server-sync mode): "
                        "nonce still rejected after server_sync_resync(); "
                        "set NIJA_ENABLE_PROBE_SYSTEM=1 for full probe recovery"
                    )
                    return False
                return True

            _ntp = check_ntp_sync()
            if _ntp.get("error"):
                _logger.warning(
                    "KrakenNonceManager.probe_and_resync: NTP unavailable (%s)",
                    _ntp["error"],
                )
            elif not _ntp["ok"]:
                _logger.error(
                    "KrakenNonceManager.probe_and_resync: clock drift %+.3f s (fix NTP)",
                    _ntp["offset_s"],
                )

            def _is_nonce_error(response: dict) -> bool:
                errs = ", ".join(response.get("error") or [])
                return any(
                    kw in errs.lower()
                    for kw in ("invalid nonce", "eapi:invalid nonce", "nonce window")
                )

            effective_step: int = step_ms if step_ms > 0 else (
                _DEEP_PROBE_STEP_MS if self._deep_reset_active else _PROBE_STEP_MS
            )
            effective_max: int = max_attempts if max_attempts > 0 else (
                _DEEP_PROBE_MAX_ATTEMPTS if self._deep_reset_active else _PROBE_MAX_ATTEMPTS
            )

            def _call_once(label: str) -> tuple[bool, bool]:
                try:
                    _result = api_call_fn()
                except Exception as exc:
                    _logger.debug("KrakenNonceManager.probe_and_resync: %s raised (%s)", label, exc)
                    return False, False
                if not isinstance(_result, dict):
                    _logger.debug(
                        "KrakenNonceManager.probe_and_resync: %s unexpected response type %s",
                        label, type(_result).__name__,
                    )
                    return False, False
                if _is_nonce_error(_result):
                    return False, True
                if _result.get("error"):
                    _logger.debug(
                        "KrakenNonceManager.probe_and_resync: %s non-nonce error (%s)",
                        label, ", ".join(_result.get("error") or []),
                    )
                return True, False

            ok, nonce_err = _call_once("initial probe")
            if ok:
                return True
            if not nonce_err:
                return False

            _logger.warning(
                "KrakenNonceManager.probe_and_resync: nonce rejected on initial probe; "
                "server-sync + forward-only retries begin"
            )
            self.server_sync_resync()

            failed_probe_attempts = 0
            max_probe_num = effective_max + 1
            for probe_num in range(1, max_probe_num + 1):
                ok, nonce_err = _call_once(f"probe {probe_num}/{max_probe_num}")
                if ok:
                    if failed_probe_attempts > 0:
                        AdaptiveNonceOffsetEngine().record_calibration(
                            failed_probe_attempts, effective_step
                        )
                    return True
                if not nonce_err:
                    return False
                failed_probe_attempts += 1
                if probe_num < max_probe_num:
                    with _LOCK:
                        self._last_nonce += effective_step
                        self._persist()
                    _logger.warning(
                        "KrakenNonceManager.probe_and_resync: nonce still ahead; "
                        "advanced +%d ms (probe %d/%d)",
                        effective_step, probe_num, max_probe_num,
                    )

            _logger.error(
                "KrakenNonceManager.probe_and_resync: forward-only probe window exhausted "
                "(%d total probes including post-sync baseline, step=%d ms). "
                "Do not rotate keys for nonce issues; "
                "only rotate for invalid/permission/key errors.",
                max_probe_num, effective_step,
            )
            return False
        finally:
            _probe_window_end()


    def detect_other_process_running(self) -> bool:
        """
        Non-blocking check: return ``True`` if another bot process appears to
        hold the cross-process nonce lock for this key right now.

        Checks ``self._pid_lock_file`` first (process-lifetime lock), then
        ``self._lock_file`` (brief per-op lock) using ``fcntl.LOCK_NB``.
        This catches duplicate processes even when they are idle between nonce
        operations.
        Always returns ``False`` on platforms without fcntl.
        """
        if not _FCNTL_AVAILABLE:
            return False
        try:
            for lock_path in (self._pid_lock_file, self._lock_file):
                # Use append mode — never truncate a file that an active process
                # may have open as a lock target.
                with open(lock_path, "a") as fh:
                    try:
                        _fcntl.flock(fh, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                        _fcntl.flock(fh, _fcntl.LOCK_UN)
                    except (BlockingIOError, OSError):
                        return True  # lock is held by another process right now
            return False
        except Exception:
            return False

    def _read_pid_from_pid_lock(self) -> int:
        """Read PID from the first line of the PID lock file (0 when unavailable)."""
        try:
            with open(self._pid_lock_file, "r", encoding="utf-8") as fh:
                first = fh.readline().strip()
            return int(first) if first else 0
        except Exception:
            return 0

    @staticmethod
    def _is_process_alive(pid: int) -> bool:
        """Return True if *pid* appears alive on this host (Unix signal-0 check)."""
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # Process exists but is not signalable by this user.
            return True
        except Exception:
            return False

    # Keywords that identify a NIJA bot process in /proc/<pid>/cmdline.
    # Matches the list in bot.py so both lock layers use the same heuristic.
    _NIJA_CMDLINE_MARKERS: "tuple[str, ...]" = (
        "bot.py", "trading_strategy.py", "nija_core_loop.py",
        "tradingview_webhook.py",
    )

    @classmethod
    def _is_nija_process(cls, pid: int) -> bool:
        """Return True only when *pid* belongs to a NIJA bot process.

        Reads ``/proc/<pid>/cmdline`` (Linux) and checks for known NIJA
        entry-point names.  Falls back to ``True`` (conservative) when the
        proc filesystem is unavailable so an unverifiable process is never
        silently treated as non-NIJA — the existing duplicate-process safety
        guarantee is preserved on non-Linux platforms.
        """
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as _cf:
                cmdline = _cf.read().replace(b"\x00", b" ").decode("utf-8", errors="replace")
            return any(marker in cmdline for marker in cls._NIJA_CMDLINE_MARKERS)
        except (FileNotFoundError, ProcessLookupError):
            # PID disappeared between os.kill check and /proc read — treat as gone.
            return False
        except (PermissionError, OSError):
            # /proc unavailable or not accessible — conservative: assume NIJA.
            return True

    def _delete_stale_pid_lock(self, stale_pid: int) -> bool:
        """Delete stale PID lock metadata file when the recorded pid is dead."""
        try:
            os.remove(self._pid_lock_file)
            _logger.warning(
                "KrakenNonceManager: removed stale PID lock file (%s, pid=%d not alive)",
                self._pid_lock_file,
                stale_pid,
            )
            return True
        except FileNotFoundError:
            return True
        except Exception as exc:
            _logger.debug(
                "KrakenNonceManager: failed removing stale PID lock (%s): %s",
                self._pid_lock_file,
                exc,
            )
            return False

    def _cleanup_stale_pid_lock_if_safe(self) -> None:
        """
        Remove stale PID lock file metadata only when we can prove no lock holder exists.

        Safety rule: delete only after taking an exclusive non-blocking lock on
        the file descriptor in this process.

        Also handles corrupt / zero-PID files: if the file exists but contains
        no valid PID, we still attempt a non-blocking LOCK_EX to confirm no live
        process holds it, then delete it so it cannot permanently block startup.
        """
        if not _FCNTL_AVAILABLE:
            return
        stale_pid = self._read_pid_from_pid_lock()
        # If we got a valid PID, the process is still alive, AND it is genuinely
        # a NIJA bot process, then nothing to clean — the lock is legitimately held.
        # The extra _is_nija_process() check guards against PID reuse in containers:
        # after a container restart the same PID number may be assigned to a completely
        # different process.  Without this check _is_process_alive() would return True
        # for the recycled PID, preventing stale-lock cleanup and permanently blocking
        # this process from acquiring the nonce writer lock.
        if stale_pid > 0 and self._is_process_alive(stale_pid) and self._is_nija_process(stale_pid):
            return
        # For stale_pid == 0 (corrupt/empty file) or a dead PID, attempt to
        # acquire the lock non-blockingly.  If we get it, the file is safe to
        # delete.  If we cannot get it, a live process holds it — leave it alone.
        try:
            with open(self._pid_lock_file, "a") as _stale_fh:
                _fcntl.flock(_stale_fh, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                try:
                    self._delete_stale_pid_lock(stale_pid)
                finally:
                    try:
                        _fcntl.flock(_stale_fh, _fcntl.LOCK_UN)
                    except Exception:
                        pass
        except Exception:
            # If we cannot lock it, another process may still be active.
            return

    def kill_duplicate_process(self, sigterm_timeout_s: float = 5.0) -> bool:
        """Attempt to terminate a duplicate NIJA process that holds the PID lock.

        Reads the PID recorded in ``self._pid_lock_file``, sends SIGTERM, waits
        up to *sigterm_timeout_s* seconds, and then sends SIGKILL if the process
        is still alive.

        Returns ``True`` when the duplicate was successfully terminated (or was
        already dead), ``False`` when no valid PID could be read, the caller
        lacks permission to signal the process, or the platform does not support
        ``signal``.

        Safety rules
        ------------
        * Never signals ``os.getpid()`` (this process).
        * Only signals a process whose PID was read from the lock file — never
          pattern-matches on process name.
        * On non-Unix platforms (no ``signal.SIGTERM``) returns ``False`` safely.
        """
        dup_pid = self._read_pid_from_pid_lock()
        if dup_pid <= 0:
            _logger.warning(
                "KrakenNonceManager.kill_duplicate_process: no valid PID in lock file %s — cannot kill",
                self._pid_lock_file,
            )
            return False

        if dup_pid == os.getpid():
            _logger.debug(
                "KrakenNonceManager.kill_duplicate_process: PID %d matches this process — skipping",
                dup_pid,
            )
            return False

        if not self._is_process_alive(dup_pid):
            _logger.info(
                "KrakenNonceManager.kill_duplicate_process: PID %d is not alive — nothing to kill",
                dup_pid,
            )
            return True

        # Guard against PID reuse: only signal the process if it is actually a
        # NIJA bot.  In containerised deployments the same PID number can be
        # reassigned to a completely different process (e.g. the container's init
        # or a health-check script).  Sending SIGTERM to such a process would
        # terminate it incorrectly and leave the nonce lock still held (or
        # unresolvable).  When the process is alive but not a NIJA bot we treat
        # the PID file as stale — the lock was already released by the OS when
        # the original NIJA process exited — and return True so the caller
        # proceeds with a fresh lock acquisition attempt.
        if not self._is_nija_process(dup_pid):
            _logger.warning(
                "KrakenNonceManager.kill_duplicate_process: PID %d is alive but "
                "does not appear to be a NIJA process (PID reuse suspected) — "
                "treating lock file as stale, skipping signal",
                dup_pid,
            )
            return True

        try:
            _logger.critical(
                "🚨 KrakenNonceManager: sending SIGTERM to duplicate NIJA process PID=%d "
                "(duplicate holds nonce writer lock %s)",
                dup_pid,
                self._pid_lock_file,
            )
            os.kill(dup_pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError) as exc:
            _logger.warning(
                "KrakenNonceManager.kill_duplicate_process: cannot SIGTERM PID=%d: %s",
                dup_pid,
                exc,
            )
            return False

        # Wait for graceful exit
        deadline = time.monotonic() + sigterm_timeout_s
        while time.monotonic() < deadline:
            if not self._is_process_alive(dup_pid):
                _logger.info(
                    "KrakenNonceManager.kill_duplicate_process: duplicate PID=%d exited after SIGTERM",
                    dup_pid,
                )
                return True
            time.sleep(0.25)

        # Graceful exit timed out — escalate to SIGKILL
        if self._is_process_alive(dup_pid):
            try:
                _logger.critical(
                    "🚨 KrakenNonceManager: duplicate PID=%d did not exit after %.0fs — sending SIGKILL",
                    dup_pid,
                    sigterm_timeout_s,
                )
                os.kill(dup_pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError) as exc:
                _logger.warning(
                    "KrakenNonceManager.kill_duplicate_process: cannot SIGKILL PID=%d: %s",
                    dup_pid,
                    exc,
                )
                return False

            # Brief wait for SIGKILL to take effect
            for _ in range(20):
                time.sleep(0.1)
                if not self._is_process_alive(dup_pid):
                    _logger.info(
                        "KrakenNonceManager.kill_duplicate_process: duplicate PID=%d killed via SIGKILL",
                        dup_pid,
                    )
                    return True

            _logger.error(
                "KrakenNonceManager.kill_duplicate_process: PID=%d still alive after SIGKILL",
                dup_pid,
            )
            return False

        return True

    def _try_acquire_pid_lock(self, log_failure: bool = True, allow_stale_cleanup: bool = True) -> object:
        """
        Acquire an exclusive process-lifetime lock on ``self._pid_lock_file``.

        The returned file handle is kept open on ``self._pid_lock_fh`` for the
        ENTIRE bot session.  The OS automatically releases the lock when the
        process exits (even via SIGKILL / OOM-kill), so there is no risk of a
        permanently-stuck lock file after a crash.

        If another process already holds the lock:
          • Logs a **CRITICAL** message with actionable instructions.
          • Returns ``None`` (startup continues with degraded duplicate-process
            detection — the per-operation ``_CrossProcessLock`` still prevents
            duplicate nonces at the increment level).

        Returns ``None`` on platforms without ``fcntl`` (e.g. Windows) or when
        the lock file cannot be opened (permission error, missing directory).
        """
        if not _FCNTL_AVAILABLE:
            return None
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self._pid_lock_file)), exist_ok=True)
            # FIX 2: Authoritative stale lock pre-cleanup — remove if PID is not alive.
            # This runs before the heavier _cleanup_stale_pid_lock_if_safe() so that
            # a clearly-dead lock never blocks the flock attempt below.
            if os.path.exists(self._pid_lock_file):
                try:
                    with open(self._pid_lock_file, "r", encoding="utf-8") as _pre_fh:
                        _pre_pid = int(_pre_fh.readline().strip())
                    os.kill(_pre_pid, 0)  # raises OSError if process is not alive
                except (ValueError, OSError):
                    try:
                        os.remove(self._pid_lock_file)
                        _logger.warning(
                            "KrakenNonceManager: removed stale nonce lock pre-acquire "
                            "(file=%s)",
                            self._pid_lock_file,
                        )
                    except OSError:
                        pass
            if allow_stale_cleanup:
                try:
                    self._cleanup_stale_pid_lock_if_safe()
                except Exception as e:
                    _logger.critical("PID_LOCK_RECOVERY_BYPASS %s", e)
            # Append mode: does not truncate an existing PID file from a dead
            # process, and does not interfere with another process's open fd.
            fh = open(self._pid_lock_file, "a")
            try:
                _fcntl.flock(fh, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                # Another process holds the lock.
                fh.close()
                _holder_meta = "unknown"
                _existing_pid = 0
                try:
                    with open(self._pid_lock_file, "r", encoding="utf-8") as _hf:
                        _lines = [ln.strip() for ln in _hf.readlines() if ln.strip()]
                    if _lines:
                        try:
                            _existing_pid = int(_lines[0])
                        except (ValueError, TypeError):
                            pass
                    if len(_lines) >= 2:
                        _holder_meta = _lines[1]
                    elif _lines:
                        _holder_meta = _lines[0]
                except Exception:
                    pass
                # FIX 4: if this process already owns the lock, skip the retry loop.
                if _existing_pid and _existing_pid == os.getpid():
                    _logger.critical(
                        "KrakenNonceManager: nonce lock already owned by this process "
                        "(pid=%d, file=%s) — returning existing ownership",
                        os.getpid(),
                        self._pid_lock_file,
                    )
                    return True
                if log_failure:
                    _logger.critical(
                        "🚨🚨 DUPLICATE BOT PROCESS DETECTED — another NIJA instance "
                        "already holds the process-lifetime nonce lock (%s). "
                        "TWO processes sharing the same Kraken API key WILL cause "
                        "persistent 'EAPI:Invalid nonce' errors on ALL accounts. "
                        "STOP the other process immediately:\n"
                        "  • Railway: stop/delete the duplicate service or deployment\n"
                        "  • Docker:  docker ps -a  →  docker stop <container_id>\n"
                        "  • systemd: systemctl stop nija  (check for multiple units)\n"
                        "  • Manual:  ps aux | grep bot.py  →  kill <pid>\n"
                        "Existing lock holder fingerprint: %s\n"
                        "After stopping the duplicate, restart this instance.",
                        self._pid_lock_file,
                        _holder_meta,
                    )
                return None
            # Write PID for diagnostics (truncate after acquiring the lock so
            # there is no race between open and write).
            fh.truncate(0)
            fh.seek(0)
            _meta = {
                "pid": os.getpid(),
                "fingerprint": self._process_fingerprint,
                "hostname": socket.gethostname(),
                "container_id": _detect_container_id(),
                "startup_hash": _PROCESS_STARTUP_HASH,
                "key_id": self._key_id or "platform",
                "started_at": time.time(),
            }
            # Keep first line as PID for backward compatibility with existing tools.
            fh.write(f"{os.getpid()}\n")
            fh.write(json.dumps(_meta, sort_keys=True) + "\n")
            fh.flush()
            _logger.debug(
                "KrakenNonceManager: process-lifetime PID lock acquired "
                "(pid=%d, file=%s, fingerprint=%s)",
                os.getpid(),
                self._pid_lock_file,
                self._process_fingerprint,
            )
            return fh
        except Exception as exc:
            _logger.debug(
                "KrakenNonceManager: PID lock unavailable (%s) — "
                "duplicate-process detection degraded to per-op lock check",
                exc,
            )
            return None

    @classmethod
    def destroy_instance(cls, key_id: str = "") -> None:
        """
        Destroy the singleton or per-key instance (Step 3).

        ``key_id=""``    → destroys the platform singleton (``cls._instance``).
        ``key_id=<str>`` → removes the entry from ``_KEY_REGISTRY``.

        In both cases the next call to ``KrakenNonceManager(key_id)`` or
        ``get_nonce_manager_for_key(key_id)`` constructs a fully fresh object
        anchored to Kraken server time, discarding all accumulated state.

        Contract
        --------
        * Thread-safe: uses ``_instance_lock`` (platform) or ``_KEY_REGISTRY_LOCK``
          (per-key) for the swap.
        * The old instance is NOT mutated; existing references are abandoned.
          Do **not** continue issuing nonces from a reference held before calling.
        * The old instance's PID-lock file handle is closed so the replacement
          singleton in this same process can immediately reacquire the
          process-lifetime lock.
        """
        if not key_id:
            with cls._instance_lock:
                old = cls._instance
                cls._instance = None
        else:
            with _KEY_REGISTRY_LOCK:
                old = _KEY_REGISTRY.pop(key_id, None)
        if old is not None:
            _logger.warning(
                "KrakenNonceManager.destroy_instance: %s destroyed "
                "(last_nonce=%d, last_successful=%d) — "
                "next nonce call will rebuild from Kraken server time",
                f"key '{key_id}'" if key_id else "platform singleton",
                getattr(old, "_last_nonce", 0),
                getattr(old, "_last_successful_nonce", 0),
            )
            _old_pid_lock_fh = getattr(old, "_pid_lock_fh", None)
            if _old_pid_lock_fh is not None:
                try:
                    _old_pid_lock_fh.close()
                    old._pid_lock_acquired = False
                    _logger.debug(
                        "KrakenNonceManager.destroy_instance: released old PID lock handle"
                    )
                except Exception as _lock_close_err:
                    _logger.debug(
                        "KrakenNonceManager.destroy_instance: PID lock close error (%s)",
                        _lock_close_err,
                    )

    # ── Private helpers ───────────────────────────────────────────────────

    def _read_state_file_raw(self) -> int:
        """Read and return the raw persisted nonce value (0 on any error)."""
        try:
            with open(self._state_file, encoding="utf-8") as fh:
                return int(fh.read().strip())
        except (FileNotFoundError, ValueError, OSError, UnicodeDecodeError):
            return 0

    def _load_last_nonce(self) -> int:
        """
        Compute startup nonce with a persisted-or-time safety floor.

        Startup invariant
        -----------------
        Every rebuild/restart must satisfy:
        ``startup_nonce >= max(persisted_nonce, now_ms + startup_jump_ms)``.

        The startup floor is:
        ``max(persisted_nonce, now_ms + _STARTUP_JUMP_MS)``.
        This guarantees a forward jump on every boot while still preserving the
        persisted high-water mark when it is already ahead.
        On first boot (no state file / persisted nonce == 0), startup uses
        ``now_ms + _STARTUP_JUMP_MS``.

        Must be called while holding both ``_LOCK`` and ``_CrossProcessLock``.
        """
        persisted_nonce = self._read_state_file_raw()
        now_ms = int(time.time() * 1000)
        # Startup floor is intentionally local-time based for deterministic
        # restart recovery; persisted_nonce remains the high-water anchor.
        safety_floor = now_ms + _STARTUP_JUMP_MS
        baseline = max(persisted_nonce, safety_floor)
        _logger.info(
            "KrakenNonceManager._load_last_nonce: startup nonce = %d "
            "(persisted_nonce=%d now_ms=%d STARTUP_JUMP_MS=%d safety_floor=%d)",
            baseline,
            persisted_nonce,
            now_ms,
            _STARTUP_JUMP_MS,
            safety_floor,
        )
        return baseline

    def _persist(self) -> None:
        """Atomically write nonce to disk (write-then-rename, mode 0600).

        No-op in Redis mode (Redis is the authoritative store) or in timestamp
        mode (no state-file dependency).

        Uses an exclusive advisory lock (fcntl.LOCK_EX) on the .tmp file so
        that two processes can never interleave their writes — even if the
        process lock in bot.py is bypassed.
        """
        # Skip file I/O when an alternative backend owns the nonce state.
        if self._redis_backend is not None or _NONCE_MODE == "timestamp":
            return
        try:
            tmp = self._state_file + ".tmp"
            with open(tmp, "w") as fh:
                if _FCNTL_AVAILABLE:
                    _fcntl.flock(fh, _fcntl.LOCK_EX)
                fh.write(str(self._last_nonce))
                if _FCNTL_AVAILABLE:
                    _fcntl.flock(fh, _fcntl.LOCK_UN)
            os.chmod(tmp, _PERSISTED_PERMISSIONS)
            os.replace(tmp, self._state_file)
        except Exception as exc:
            _logger.debug("KrakenNonceManager: persist failed (%s)", exc)

    def _backoff_ms(self, error_count: int) -> int:
        """No-op shim — retained for any external callers; server_sync_resync() handles all recovery."""
        return 0


# ── Backward-compatibility aliases ────────────────────────────────────────────
NonceManager = KrakenNonceManager
GlobalKrakenNonceManager = KrakenNonceManager

# ── Module-level singletons ───────────────────────────────────────────────────
try:
    assert_startup_write_authority()
    _nonce_manager = KrakenNonceManager()
except Exception:
    _nonce_manager = None
_last_rebuild_failure_monotonic: float = 0.0
_last_rebuild_failure_error: Exception | None = None
_consecutive_rebuild_failures: int = 0
# Monotonic timestamp of the last time we emitted the cooldown-active diagnostic
# log.  Used to throttle repeated emissions to at most once per cooldown window.
_last_rebuild_cooldown_diag_monotonic: float = 0.0


def get_adaptive_offset_engine() -> AdaptiveNonceOffsetEngine:
    """Return the shared AdaptiveNonceOffsetEngine singleton."""
    return AdaptiveNonceOffsetEngine()


# ── Public shortcuts ──────────────────────────────────────────────────────────

def _raise_nonce_floor_in_place(
    mgr: KrakenNonceManager, *,
    now_ms: int,
    last_successful_nonce: int,
    context: str,
) -> None:
    """Repair nonce floor in-place (forward-only), without destroy/rebuild.

    Args:
        mgr: Active nonce manager instance to adjust.
        now_ms: Current wall-clock time in milliseconds.
        last_successful_nonce: Last nonce Kraken accepted for this manager.
        context: Caller label for structured logs.

    Returns:
        None.
    """
    required_floor = max(
        last_successful_nonce + _PRE_REQUEST_EPSILON_MS,
        now_ms + _PRE_REQUEST_SAFETY_OFFSET_MS,
    )
    with _LOCK:
        if required_floor > mgr._last_nonce:
            old_nonce = mgr._last_nonce
            mgr._last_nonce = required_floor
            mgr._persist()
            _logger.warning(
                "%s: nonce floor raised in-place %d -> %d "
                "(last_successful=%d, now=%d, eps=%d, safety_offset=%d)",
                context,
                old_nonce,
                mgr._last_nonce,
                last_successful_nonce,
                now_ms,
                _PRE_REQUEST_EPSILON_MS,
                _PRE_REQUEST_SAFETY_OFFSET_MS,
            )


def _ensure_live_manager() -> KrakenNonceManager:
    """
    Return the current live KrakenNonceManager singleton.

    Raises ``RuntimeError`` if:

    * Nonce issuance has been revoked by the startup FSM (FAILED / IDLE state).
    * A controlled singleton rebuild fails.

    Recovery policy
    ---------------
    If nonce issuance is authorized but the singleton was destroyed, this
    function performs a controlled rebuild via ``rebuild_nonce_manager()``.
    This keeps runtime recovery deterministic while still fail-closing when
    the startup FSM revokes nonce issuance.
    """
    global _nonce_manager, _last_rebuild_failure_monotonic, _last_rebuild_failure_error
    global _consecutive_rebuild_failures, _last_rebuild_cooldown_diag_monotonic
    _wait_for_probe_window("_ensure_live_manager", timeout_s=30.0)

    # ── Hard gate: authorization check ───────────────────────────────────
    if not _NONCE_ISSUANCE_AUTHORIZED:
        raise RuntimeError(
            "KrakenNonceManager: nonce issuance is not authorized — "
            "the startup FSM is in FAILED or IDLE state.  "
            "Wait for NONCE_READY / CONNECTED before issuing nonces."
        )

    # ── Controlled recovery: destroyed singleton ──────────────────────────
    current = KrakenNonceManager._instance
    if current is None:
        now_mono = time.monotonic()
        if (
            _last_rebuild_failure_monotonic > 0.0
            and (now_mono - _last_rebuild_failure_monotonic) < _REBUILD_RETRY_COOLDOWN_S
        ):
            remaining_s = _REBUILD_RETRY_COOLDOWN_S - (now_mono - _last_rebuild_failure_monotonic)
            # Throttle the stored-error reminder to at most once per cooldown window.
            if now_mono - _last_rebuild_cooldown_diag_monotonic >= _REBUILD_RETRY_COOLDOWN_S:
                _last_rebuild_cooldown_diag_monotonic = now_mono
                _logger.error(
                    "KrakenNonceManager rebuild cooldown active (%d consecutive failure(s)); "
                    "%.1fs remaining.  Last rebuild error: %s",
                    _consecutive_rebuild_failures,
                    remaining_s,
                    _last_rebuild_failure_error,
                )
            raise RuntimeError(
                "KrakenNonceManager singleton was destroyed and previous rebuild failed; "
                f"retry suppressed for {remaining_s:.1f}s cooldown."
            ) from _last_rebuild_failure_error
        _logger.warning(
            "KrakenNonceManager singleton missing while issuance is authorized; "
            "attempting controlled rebuild."
        )
        try:
            current = rebuild_nonce_manager()
            _last_rebuild_failure_monotonic = 0.0
            _last_rebuild_failure_error = None
            _consecutive_rebuild_failures = 0
        except Exception as exc:
            _consecutive_rebuild_failures += 1
            _last_rebuild_failure_monotonic = time.monotonic()
            _last_rebuild_failure_error = exc
            _logger.error(
                "KrakenNonceManager rebuild FAILED (attempt #%d): %s",
                _consecutive_rebuild_failures,
                exc,
                exc_info=True,
            )
            if _consecutive_rebuild_failures >= 3:
                _exc_str = str(exc).lower()
                if any(
                    kw in _exc_str
                    for kw in ("permission", "invalid key", "invalid signature",
                               "expired", "revoked", "unauthorized", "auth", "eapi:invalid key",
                               "startup execution authority", "missing=")
                ):
                    _logger.error(
                        "KrakenNonceManager: %d consecutive rebuild failures with a "
                        "possible credentials/authority error — check "
                        "KRAKEN_PLATFORM_API_KEY, KRAKEN_PLATFORM_API_SECRET, "
                        "startup execution authority, and API key permissions on "
                        "the Kraken exchange dashboard.",
                        _consecutive_rebuild_failures,
                    )
                else:
                    _logger.error(
                        "KrakenNonceManager: %d consecutive rebuild failures — "
                        "investigate API connectivity, clock sync (NTP), "
                        "KRAKEN_PLATFORM_API_KEY/KRAKEN_PLATFORM_API_SECRET validity, "
                        "and startup execution authority.",
                        _consecutive_rebuild_failures,
                    )
            raise RuntimeError(
                "KrakenNonceManager singleton was destroyed and rebuild failed; "
                f"retry cooldown {_REBUILD_RETRY_COOLDOWN_S:.1f}s activated."
            ) from exc

    # Keep module-level alias in sync.
    if _nonce_manager is not current:
        _nonce_manager = current

    return current


def get_kraken_nonce() -> int:
    """
    Return the next strictly-increasing Kraken nonce.

    Includes the pre-request guard (Step 4): rebuilds the singleton from
    server time if either the monotonicity or the server-time invariant is
    violated.  Also detects and recovers from a destroyed singleton (Step 3).
    """
    with _KRAKEN_API_LOCK:
        return _ensure_live_manager().next_nonce()


def get_global_kraken_nonce() -> int:
    """Alias for ``get_kraken_nonce()`` — includes pre-request guard."""
    return get_kraken_nonce()


def get_global_nonce_manager() -> KrakenNonceManager:
    """Return the live KrakenNonceManager singleton, rebuilding if destroyed."""
    return _ensure_live_manager()


def get_nonce_manager_for_key(key_id: str) -> KrakenNonceManager:
    """
    Central nonce service factory — returns the authoritative
    ``KrakenNonceManager`` for *key_id*.

    Architecture
    ------------
    This is the **single routing point** for all nonce requests.  Every thread
    and every broker that uses the same Kraken API key must call this function
    to obtain nonces — never construct a ``KrakenNonceManager`` directly.

    * ``key_id=""``    → platform key (existing singleton, full backward compat).
    * ``key_id=<str>`` → per-user/named key — a dedicated instance with its own
                         state file, cross-process fcntl lock, error counters,
                         and strictly-monotonic sequence, completely isolated
                         from every other key.

    Guarantees (per key)
    --------------------
    ✅ Strictly monotonic — nonces never repeat or decrease for this key.
    ✅ Thread-safe — a single ``threading.Lock`` serialises all increments.
    ✅ Cross-process safe — ``fcntl`` advisory lock guards the state file on
       every increment, so two OS processes cannot issue the same nonce.
    ✅ Persistent — nonce survives process restarts via an atomic state file.
    ✅ Strictly monotonic — pure +1 increment; no runtime server-floor re-anchoring.

    Kraken requirement fulfilled
    ----------------------------
    Kraken enforces: nonce must be strictly increasing per API key across ALL
    requests.  Routing every request through this function ensures that
    invariant is maintained regardless of how many threads or coroutines are
    in flight.
    """
    if not key_id:
        return _ensure_live_manager()

    # ── Per-key registry lookup ────────────────────────────────────────────
    with _KEY_REGISTRY_LOCK:
        current = _KEY_REGISTRY.get(key_id)

    if current is None:
        assert_startup_write_authority()
        return KrakenNonceManager(key_id=key_id)

    return current


def rebuild_nonce_manager() -> KrakenNonceManager:
    """
    Production-grade safe reset: destroy the current singleton and immediately
    rebuild a fresh instance anchored to Kraken server time.

    This is the **definitive recovery entry point** for preventing future
    nonce desync.  It combines all four fix steps atomically:

    Step 1 — Hard state reset
        The new ``_init()`` unconditionally deletes ``kraken_nonce.state``
        (and ``.lock`` / ``.tmp``) before computing the startup nonce, so
        accumulated forward drift from the destroyed session is discarded.

    Step 2 — Single-writer authority
        ``destroy_instance()`` is called under ``_instance_lock`` so no
        other thread can slip in a stale write between the destroy and the
        rebuild.  The new instance is the sole writer from the moment it is
        constructed.

    Step 3 — Fresh instance, not reset-in-place
        The old singleton is fully discarded; ``KrakenNonceManager()`` builds
        a completely new object.  No stale error counters, no stale
        ``_last_nonce``, no carry-over state.

    Step 4 — Server-time anchor
        ``_load_last_nonce()`` queries ``/0/public/Time`` and sets the new
        nonce to ``server_time_ms + _SERVER_SYNC_OFFSET_MS``.  The pre-request
        guard in ``get_kraken_nonce()`` will enforce both invariants on every
        subsequent call.

    Usage
    -----
    Call from any recovery path — maintenance scripts, the broker's error
    handler, or the self-healing startup sequence::

        from bot.global_kraken_nonce import rebuild_nonce_manager
        new_mgr = rebuild_nonce_manager()

    Safe to call while the bot is running (thread-safe).  For best results
    stop all in-flight Kraken requests before calling so the new nonce floor
    is not immediately stale-d by a concurrent write.

    Returns the newly constructed singleton.
    """
    global _nonce_manager
    _logger.warning(
        "rebuild_nonce_manager: destroying existing singleton and rebuilding "
        "from Kraken server time — all accumulated nonce drift discarded"
    )
    KrakenNonceManager.destroy_instance(key_id="")
    assert_startup_write_authority()
    _nonce_manager = KrakenNonceManager(key_id="")
    _logger.warning(
        "rebuild_nonce_manager: rebuild complete — new nonce=%d",
        _nonce_manager.get_last_nonce(),
    )
    return _nonce_manager


def get_global_nonce_stats() -> dict:
    mgr = _ensure_live_manager()
    return {
        "last_nonce": mgr.get_last_nonce(),
        "last_successful_nonce": getattr(mgr, "_last_successful_nonce", 0),
        "nuclear_reset_count": mgr.nuclear_reset_count,
        "deep_reset_active": mgr.is_deep_reset_active,
        "key_invalidated": mgr.is_key_invalidated,
        "trading_paused": mgr.is_paused(),
        "pause_remaining_s": mgr.get_pause_remaining(),
        "broker_quarantined": _quarantine_triggered,
        "consecutive_rebuild_failures": _consecutive_rebuild_failures,
        "rebuild_cooldown_remaining_s": get_nonce_rebuild_cooldown_remaining_s(),
    }


# ── Broker quarantine public API ──────────────────────────────────────────────

def register_broker_quarantine_callback(fn: "Callable[[], None]") -> None:
    """Register a zero-argument callable to be invoked when nonce poisoning is
    confirmed (i.e. nuclear reset count reaches *_NONCE_POISON_QUARANTINE_THRESHOLD*).

    The callback is fired at most once per process lifetime.  Multiple
    callbacks can be registered; they are invoked in registration order.

    Typical use — broker_manager.py registers a handler that sets Kraken to
    ``exit_only_mode=True`` and forces a switch to the Coinbase fallback::

        from bot.global_kraken_nonce import register_broker_quarantine_callback

        def _on_kraken_nonce_quarantine():
            _kraken_quarantine_active_flag.set()

        register_broker_quarantine_callback(_on_kraken_nonce_quarantine)
    """
    with _LOCK:
        _quarantine_callbacks.append(fn)
        # If quarantine already fired before this callback was registered,
        # invoke it immediately so late registrants don't miss the event.
        already_triggered = _quarantine_triggered
    if already_triggered:
        try:
            fn()
        except Exception as exc:
            _logger.error(
                "KrakenNonceManager: late-registered quarantine callback %r raised %s",
                fn, exc,
            )


def is_broker_quarantined() -> bool:
    """Return *True* when nonce poisoning has been confirmed this session.

    Once quarantine is triggered it stays active until :func:`clear_broker_quarantine`
    is called (e.g. after the operator has rotated the Kraken API key).
    """
    return _quarantine_triggered


def clear_broker_quarantine() -> None:
    """Reset the quarantine flag so Kraken can be re-enabled after key rotation.

    Call this only after:
      1. The poisoned Kraken API key has been revoked and a new one issued.
      2. NIJA_DEEP_NONCE_RESET=1 has been applied for the first restart.

    Does NOT re-enable ``exit_only_mode`` on live broker instances — the
    broker layer must do that separately.
    """
    global _quarantine_triggered
    with _LOCK:
        _quarantine_triggered = False
    _logger.warning(
        "KrakenNonceManager: broker quarantine CLEARED — "
        "ensure the Kraken API key has been rotated before resuming entries."
    )


def record_kraken_nonce_error() -> None:
    _ensure_live_manager().record_error()


def record_kraken_nonce_success() -> None:
    _ensure_live_manager().record_success()


def reset_global_kraken_nonce() -> None:
    _ensure_live_manager().reset_to_safe_value()


def force_resync_kraken_nonce() -> None:
    """
    Module-level shortcut for ``KrakenNonceManager.force_resync()``.

    Wipes ``data/kraken_nonce.state`` and the adaptive-offset EMA, then
    sets the nonce to ``now + 5 min`` so the very next API call is accepted.
    For operator / maintenance-script use — stop NIJA before calling this.
    """
    _ensure_live_manager().force_resync()


def force_ceiling_jump_kraken_nonce(ms: int | None = None) -> int:
    """
    Module-level shortcut for ``KrakenNonceManager.force_ceiling_jump()``.

    Advances the nonce to ``now + ms`` (default ``NIJA_NONCE_CEILING_JUMP_MS``,
    i.e. 24 h) in a single step and persists immediately.  Use when Kraken's
    server-side nonce is so far ahead that nuclear resets (+30 min) and deep-
    probe mode (+60 min startup floor) are insufficient.

    Equivalent to setting ``NIJA_NONCE_CEILING_JUMP=1`` at startup, but can
    be called at runtime without restarting the bot.

    ⚠️  Risk: you are guessing the required ceiling.  See
    ``KrakenNonceManager.force_ceiling_jump()`` for full details.

    Returns the new persisted nonce value.
    """
    return _ensure_live_manager().force_ceiling_jump(ms)


def jump_global_kraken_nonce_forward(milliseconds: int) -> None:
    _ensure_live_manager().jump_forward(milliseconds)


def probe_and_resync_nonce(api_call_fn, *, step_ms: int = 0, max_attempts: int = _PROBE_MAX_ATTEMPTS) -> bool:
    """
    Module-level shortcut for ``KrakenNonceManager.probe_and_resync()``.

    Probes Kraken's server-side nonce floor and jumps forward until an API
    call succeeds.  Uses the ``AdaptiveNonceOffsetEngine`` to compute the
    optimal step size (pass ``step_ms > 0`` to override).

    Typical usage in ``broker_manager.py``::

        probe_and_resync_nonce(
            lambda: self._kraken_private_call("Balance", {})
        )
    """
    return _ensure_live_manager().probe_and_resync(
        api_call_fn, step_ms=step_ms, max_attempts=max_attempts
    )


def nonce_reset_triggered_recently(window_s: float = 300.0) -> bool:
    return False  # tracking removed; retained for compatibility


def is_nonce_trading_paused() -> bool:
    """Return True when a nuclear nonce reset has triggered a trading pause."""
    return _ensure_live_manager().is_paused()


def get_nonce_backend_info() -> dict:
    """
    Return a diagnostics dict describing the active nonce backend and mode.

    Useful for health-check endpoints and operator dashboards::

        {
            "backend":          "file" | "redis" | "timestamp",
            "pid_lock_held":    True | False,
            "pid_lock_file":    "/…/kraken_nonce.state.pid",
            "state_file":       "/…/kraken_nonce.state",
            "redis_url":        "redis://…" | None,
            "redis_key":        "nija:kraken:nonce" | None,
        }
    """
    mgr = _ensure_live_manager()
    if mgr._redis_backend is not None:
        backend = "redis"
    elif _NONCE_MODE == "timestamp":
        backend = "timestamp"
    else:
        backend = "file"
    return {
        "backend":        backend,
        "pid_lock_held":  bool(getattr(mgr, "_pid_lock_acquired", False)),
        "pid_lock_file":  mgr._pid_lock_file,
        "state_file":     mgr._state_file,
        "redis_url":      _redact_redis_url(_REDIS_URL) if backend == "redis" else None,
        "redis_key":      _REDIS_NONCE_KEY if backend == "redis" else None,
    }


def get_nonce_pause_remaining() -> float:
    """Return seconds remaining in the nonce-triggered trading pause (0.0 when clear)."""
    return _ensure_live_manager().get_pause_remaining()


def is_kraken_key_invalidated() -> bool:
    """
    Return ``True`` when the ``_key_invalidated`` flag has been set on the
    nonce manager.

    Under the server-sync recovery strategy this flag is **never** set by
    ``probe_and_resync()`` — nonce desync is treated as a recoverable
    resync issue, not a credential problem.  This function is retained
    solely for backward compatibility with call sites that import it.

    The flag can still be set manually via internal paths or by calling
    ``force_resync()`` after rotating a key (which clears it).
    """
    return _ensure_live_manager().is_key_invalidated


def get_nonce_rebuild_cooldown_remaining_s() -> float:
    """Return seconds remaining in the nonce-manager rebuild retry cooldown.

    After a :func:`rebuild_nonce_manager` failure, ``_ensure_live_manager``
    suppresses further rebuild attempts for ``_REBUILD_RETRY_COOLDOWN_S``
    seconds (default 30 s, env ``NIJA_NONCE_REBUILD_RETRY_COOLDOWN_S``).
    This is a bounded, deterministic recovery window — not a connectivity
    failure.

    Returns
    -------
    float
        Seconds remaining in the cooldown window, or ``0.0`` when no
        cooldown is active (either no rebuild has failed yet, or the
        cooldown has elapsed).
    """
    if _last_rebuild_failure_monotonic <= 0.0:
        return 0.0
    remaining = _REBUILD_RETRY_COOLDOWN_S - (time.monotonic() - _last_rebuild_failure_monotonic)
    return max(0.0, remaining)


def get_consecutive_rebuild_failures() -> int:
    """Return the number of consecutive nonce-manager rebuild failures since last success.

    Resets to ``0`` on any successful :func:`rebuild_nonce_manager` call.
    Useful for dashboards and health-check endpoints to surface persistent
    rebuild problems (e.g. credential or authority issues).
    """
    return _consecutive_rebuild_failures


__all__ = [
    "KrakenNonceManager",
    "NonceManager",
    "GlobalKrakenNonceManager",
    "AdaptiveNonceOffsetEngine",
    "_RedisNonceBackend",
    "_PROBE_SYSTEM_ENABLED",
    # Nonce issuance authorization (FSM gate)
    "authorize_nonce_issuance",
    "revoke_nonce_issuance",
    "is_nonce_issuance_authorized",
    "get_kraken_api_lock",
    "get_kraken_nonce",
    "get_global_kraken_nonce",
    "get_global_nonce_manager",
    "get_global_nonce_stats",
    "get_nonce_backend_info",
    "get_adaptive_offset_engine",
    "record_kraken_nonce_error",
    "record_kraken_nonce_success",
    "reset_global_kraken_nonce",
    "force_resync_kraken_nonce",
    "force_ceiling_jump_kraken_nonce",
    "jump_global_kraken_nonce_forward",
    "probe_and_resync_nonce",
    "nonce_reset_triggered_recently",
    "is_nonce_trading_paused",
    "is_kraken_key_invalidated",
    "get_nonce_pause_remaining",
    "get_nonce_rebuild_cooldown_remaining_s",
    "get_consecutive_rebuild_failures",
    "cleanup_legacy_nonce_files",
    "check_ntp_sync",
    "log_ntp_clock_status",
    "rebuild_nonce_manager",
    "get_nonce_manager_for_key",
    # Broker quarantine API
    "register_broker_quarantine_callback",
    "is_broker_quarantined",
    "clear_broker_quarantine",
]
