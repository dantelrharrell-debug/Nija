"""Rev 135 static contract: every runtime entry path installs the capital stall protections.

The canonical chain is start.sh -> scripts/canonical_runtime_launcher_v26.py -> main.py.
The Render and Docker entrypoints both resolve to start.sh.  The launcher must install
the v35 stall guard and v37 sticky-success layers (fail closed) BEFORE main.py runs, and
the v35 guard must import the identity module that binds observations.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts" / "canonical_runtime_launcher_v26.py"


def _func(tree: ast.Module, name: str) -> ast.FunctionDef:
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _calls(fn: ast.FunctionDef) -> list[str]:
    return [n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]


def _tree() -> ast.Module:
    return ast.parse(LAUNCHER.read_text(encoding="utf-8"))


def test_launcher_installs_v35_and_v37_before_main_runs():
    tree = _tree()
    holders = [
        fn for fn in tree.body
        if isinstance(fn, ast.FunctionDef)
        and "_install_capital_refresh_stall_guard" in _calls(fn)
        and "_install_capital_refresh_sticky_success" in _calls(fn)
    ]
    assert holders, "no launcher function installs both v35 and v37"
    calls = _calls(holders[0])
    assert calls.index("_install_capital_refresh_stall_guard") < calls.index(
        "_install_capital_refresh_sticky_success"
    )
    # the main.py runner must not be reached from the same prebot function
    assert "_run_main_once" not in calls and "_run_main" not in calls


def test_each_capital_installer_fails_closed_and_requires_attestation():
    tree = _tree()
    for name, flag in (
        ("_install_capital_refresh_stall_guard", "NIJA_CAPITAL_REFRESH_STALL_GUARD_V36_INSTALLED"),
        ("_install_capital_refresh_sticky_success", "NIJA_CAPITAL_REFRESH_STICKY_SUCCESS_V37_INSTALLED"),
    ):
        src = ast.get_source_segment(LAUNCHER.read_text(encoding="utf-8"), _func(tree, name))
        assert src.count("raise RuntimeError") >= 3, name
        assert flag in src, name


def test_v35_guard_requires_identity_module_and_no_silent_fallback():
    src = (ROOT / "bot" / "capital_refresh_stall_guard_v35.py").read_text(encoding="utf-8")
    assert "capital_observation_identity" in src
    assert "observation_identity_check" in src
    v37 = (ROOT / "bot" / "capital_refresh_sticky_success_v37_patch.py").read_text(encoding="utf-8")
    assert "identity_support_missing" in v37  # fail closed when v35 lacks identity support


def test_container_images_copy_the_bot_package_and_launcher():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY . ." in dockerfile and "COPY scripts/ scripts/" in dockerfile
    start = (ROOT / "start.sh").read_text(encoding="utf-8")
    assert "scripts/canonical_runtime_launcher_v26.py" in start
    entry = (ROOT / "scripts" / "render_entrypoint.sh").read_text(encoding="utf-8")
    assert "start.sh" in entry
