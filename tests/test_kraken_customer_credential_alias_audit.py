"""The customer alias audit reports state and env names, never values."""

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
pytest.importorskip("bot.broker_manager")

import kraken_customer_credential_alias_audit as audit  # noqa: E402



def _value(tag):
    return "-".join(("fixture", tag, "1"))


KEY, SECRET, OTHER_KEY, OTHER_SECRET = _value("k"), _value("s"), _value("k2"), _value("s2")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for prefix in ("DAIVON", "DAIVON_FRAZIER"):
        for suffix in ("API_KEY", "API_SECRET"):
            monkeypatch.delenv(f"KRAKEN_USER_{prefix}_{suffix}", raising=False)


@pytest.mark.parametrize("env,state,allowed", [
    ({}, "missing", False),
    ({"DAIVON_API_KEY": KEY, "DAIVON_API_SECRET": SECRET}, "complete", True),
    ({"DAIVON_API_KEY": KEY, "DAIVON_FRAZIER_API_KEY": KEY, "DAIVON_FRAZIER_API_SECRET": SECRET},
     "incomplete", False),
    ({"DAIVON_API_KEY": KEY, "DAIVON_API_SECRET": SECRET,
      "DAIVON_FRAZIER_API_KEY": OTHER_KEY, "DAIVON_FRAZIER_API_SECRET": OTHER_SECRET}, "conflicting", False),
])
def test_audit_reports_state_without_values(monkeypatch, capsys, env, state, allowed):
    for name, value in env.items():
        monkeypatch.setenv(f"KRAKEN_USER_{name}", value)
    code = audit.main(["--user", "daivon_frazier"])
    out = capsys.readouterr().out
    (report,) = json.loads(out)
    assert report["state"] == state and report["connect_allowed"] is allowed
    assert code == (0 if allowed else 1)
    assert report["primary_alias"] == ["KRAKEN_USER_DAIVON_API_KEY", "KRAKEN_USER_DAIVON_API_SECRET"]
    for value in (KEY, SECRET, OTHER_KEY, OTHER_SECRET):
        assert value not in out
