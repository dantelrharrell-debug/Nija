"""The customer alias audit reports state and env names, never values."""

import json
import os
import runpy
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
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


def test_cli_does_not_import_bot_or_normalize_aliases(monkeypatch, capsys):
    """Fresh-module run: no bot startup side effects, partial short alias stays visible."""
    for name in [m for m in sys.modules if m == "bot" or m.startswith("bot.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setenv("NIJA_KILL_SWITCH", "1")
    monkeypatch.setenv("KRAKEN_USER_DAIVON_API_KEY", KEY)
    monkeypatch.setenv("KRAKEN_USER_DAIVON_FRAZIER_API_KEY", KEY)
    monkeypatch.setenv("KRAKEN_USER_DAIVON_FRAZIER_API_SECRET", SECRET)
    env_before = dict(os.environ)
    monkeypatch.setattr(sys, "argv", ["audit", "--user", "daivon_frazier"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(ROOT / "scripts" / "kraken_customer_credential_alias_audit.py"), run_name="__main__")
    assert exited.value.code == 1
    (report,) = json.loads(capsys.readouterr().out)
    assert report["state"] == "incomplete"
    assert report["set_alias_slots"] == ["primary", "secondary"]
    assert not [m for m in sys.modules if m == "bot" or m.startswith("bot.")]
    assert dict(os.environ) == env_before


def test_explicit_mapping_is_classified_without_reading_process_env(monkeypatch):
    monkeypatch.setenv("KRAKEN_USER_DAIVON_API_KEY", KEY)
    report = audit.audit("daivon_frazier", {"KRAKEN_USER_DAIVON_API_KEY": KEY,
                                            "KRAKEN_USER_DAIVON_API_SECRET": SECRET})
    assert report["state"] == "complete"


@pytest.mark.parametrize("user_id", ["daivon_frazier", "user_daivon_frazier", "daivon-frazier", "solo"])
@pytest.mark.parametrize("names", [
    (), ("DAIVON_API_KEY",), ("DAIVON_API_KEY", "DAIVON_API_SECRET"),
    ("DAIVON_API_KEY", "DAIVON_FRAZIER_API_KEY", "DAIVON_FRAZIER_API_SECRET"),
    ("SOLO_API_KEY", "SOLO_API_SECRET"), ("USER_DAIVON_FRAZIER_API_SECRET",),
])
def test_classification_matches_v90(monkeypatch, user_id, names):
    v90 = pytest.importorskip("bot.kraken_user_connection_convergence_v90_patch")
    for prefix in ("DAIVON", "DAIVON_FRAZIER", "USER_DAIVON_FRAZIER", "SOLO"):
        for suffix in ("API_KEY", "API_SECRET"):
            monkeypatch.delenv(f"KRAKEN_USER_{prefix}_{suffix}", raising=False)
    for name in names:
        monkeypatch.setenv(f"KRAKEN_USER_{name}", SECRET if name.endswith("SECRET") else KEY)
    assert audit.credential_state(user_id, dict(os.environ)) == v90.kraken_user_credential_state(user_id)
