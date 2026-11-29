"""Offline assertions for the Render TEST-only startup wrapper."""
import os
from pathlib import Path
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "start_tiq72_isolated_test.sh"
COMMIT = "1" * 40
SAFE = {
    "RENDER_SERVICE_ID": "srv-dbqeqgqfngtc73fcphhg",
    "RENDER_GIT_COMMIT": COMMIT,
    "TIQ72_APPROVED_TEST_COMMIT": COMMIT,
    "TIQ72_INTERNAL_SANDBOX_ROUTE_REVIEW": "APPROVED_INTERNAL_TEST_ONLY",
    "TIQ72_ISOLATED_BUILD_SCOPE": "holding-test-only",
    "TIQ72_LIVE_PAYMENTS_ENABLED": "false",
    "STRIPE_LIVE_MODE": "false",
    "NIJA_GAME_REPORTS_ENABLED": "false",
    "NIJA_GAME_BROWSER_CHECKOUT_ENABLED": "false",
}


@pytest.fixture
def launcher(tmp_path):
    fake = tmp_path / "node"
    fake.write_text(
        "#!/bin/sh\nprintf '%s' \"$1\" > \"$MARKER\"\n",
        encoding="utf-8",
    )
    fake.chmod(0o700)
    marker = tmp_path / "ran-node"

    def run(env, *args):
        return subprocess.run(
            ["/bin/sh", str(SCRIPT), *args],
            env={**env, "PATH": str(tmp_path), "MARKER": os.fspath(marker)},
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )

    return run, marker


def test_check_does_not_launch_but_approved_service_launches_existing_host(launcher):
    run, marker = launcher
    assert run(SAFE, "--check").returncode == 0
    assert not marker.exists()
    assert run(SAFE).returncode == 0
    assert marker.read_text() == "web/trading-challenge/server/tiq72-internal-sandbox-http-host.mjs"


@pytest.mark.parametrize("name", list(SAFE))
def test_missing_setting_denies_before_node(launcher, name):
    run, marker = launcher
    env = dict(SAFE)
    env.pop(name)
    assert run(env).returncode == 2
    assert not marker.exists()


@pytest.mark.parametrize("override", [
    {"RENDER_SERVICE_ID": "unrelated"},
    {"RENDER_GIT_COMMIT": "2" * 40},
    {"RENDER_GIT_COMMIT": "short", "TIQ72_APPROVED_TEST_COMMIT": "short"},
    {"RENDER_GIT_COMMIT": "g" * 40, "TIQ72_APPROVED_TEST_COMMIT": "g" * 40},
    {"STRIPE_LIVE_MODE": "true"},
    {"NIJA_GAME_BROWSER_CHECKOUT_ENABLED": "true"},
])
def test_wrong_service_release_or_scope_denies(launcher, override):
    run, marker = launcher
    assert run({**SAFE, **override}).returncode == 2
    assert not marker.exists()


def test_unrecognized_argument_never_launches(launcher):
    run, marker = launcher
    assert run(SAFE, "--enable").returncode == 2
    assert not marker.exists()
