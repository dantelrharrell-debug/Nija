"""The shipped environment examples must never enable live or forced trading."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAIL_CLOSED = {
    "LIVE_CAPITAL_VERIFIED": "false",
    "DRY_RUN_MODE": "true",
    "FORCE_TRADE": "false",
    "FORCE_TRADE_MODE": "false",
    "LIVE_TRADING": "0",
    "LIVE_TRADING_CONFIRMED": "false",
    "HEARTBEAT_TRADE": "false",
}
NEVER_ENABLED = {
    "NIJA_UNSAFE_BYPASS_DISTRIBUTED_LOCK", "NIJA_DISABLE_WRITER_LOCK",
    "NIJA_CONFIRM_BYPASS_RISKS", "NIJA_SKIP_STARTUP_PHASE_GATE",
}


def _assignments(path: Path) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values.setdefault(key.strip(), []).append(value.split("#", 1)[0].strip().strip("'\"").lower())
    return values


def test_env_example_ships_fail_closed_trading_values():
    values = _assignments(ROOT / ".env.example")
    for key, expected in FAIL_CLOSED.items():
        assert key in values, key
        assert set(values[key]) == {expected}, (key, values[key])
    for key in NEVER_ENABLED:
        assert set(values.get(key, [])) <= {"false", "0", ""}, key


def test_setup_env_defaults_keep_live_capital_disabled():
    tree = ast.parse((ROOT / "scripts/setup_env.py").read_text())
    defaults = next(
        ast.literal_eval(node.value) for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "_DEFAULTS"
    )
    assert defaults["LIVE_CAPITAL_VERIFIED"] == "false"
    assert defaults["HEARTBEAT_TRADE"] == "false"
    assert not {"FORCE_TRADE", "FORCE_TRADE_MODE", *NEVER_ENABLED} & set(defaults)
