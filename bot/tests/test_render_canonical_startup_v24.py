from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_render_uses_protected_bootstrap_and_docker_keeps_its_default():
    render_yaml = (ROOT / "render.yaml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    # Render overrides the image default only for the named production service.
    services = re.split(r"(?m)^(?=  - type: |\S)", render_yaml)
    trading_services = [
        service
        for service in services
        if re.search(r"(?m)^    name: nija-trading-bot\s*$", service)
    ]
    assert len(trading_services) == 1
    service = trading_services[0]
    expected = {
        "runtime": "docker",
        "branch": "release/justcall-handoff-only-20261017",
        "dockerCommand": "python -S /etc/secrets/.render-ledger-bootstrap.py",
        "autoDeployTrigger": '"off"',
        "healthCheckPath": "/healthz",
    }
    for field, value in expected.items():
        assert re.findall(rf"(?m)^    {field}:[ \t]*(.*)$", service) == [value]
    assert re.findall(
        r'(?m)^      - key: PORT[ \t]*\n        value:[ \t]*(.*)$', service
    ) == ['"5000"']
    assert len(re.findall(r"(?m)^      - key: PORT[ \t]*$", service)) == 1
    assert 'CMD ["bash", "scripts/render_entrypoint.sh"]' in dockerfile
    assert "bot/canonical_broker_startup_convergence_v24.py" in dockerfile
    assert "bot/live_broker_profit_exit_convergence_v25.py" in dockerfile
    assert "bot/live_engine_profit_exit_convergence_v25.py" in dockerfile


def test_render_entrypoint_applies_source_handoff_and_compiles_v24():
    entrypoint = (ROOT / "scripts" / "render_entrypoint.sh").read_text(
        encoding="utf-8"
    )

    assert "python3 -S scripts/apply_startup_handoff_fix.py" in entrypoint
    assert "bot/canonical_broker_startup_convergence_v24.py" in entrypoint
    assert "RENDER_ENTRYPOINT_CANONICAL_HANDOFF_READY" in entrypoint
    assert "writer_first=v59" in entrypoint
    assert "single_identity=true" in entrypoint
    assert 'exec bash scripts/production_bootstrap.sh "$@"' in entrypoint


def test_secondary_venue_failure_is_broker_local_in_render_blueprint():
    render_yaml = (ROOT / "render.yaml").read_text(encoding="utf-8")
    block = render_yaml.split("- key: NIJA_REQUIRE_SECONDARY_VENUES_READY", 1)[1]

    assert 'value: "false"' in block.split("- key:", 1)[0]
    assert "NIJA_RUNTIME_AUTHORITY_CONVERGENCE_MIN_BROKERS" in render_yaml


def test_attestation_requires_v59_writer_first_and_v25_exit_safety():
    attestation = (ROOT / "scripts" / "runtime_entrypoint_attestation.py").read_text(
        encoding="utf-8"
    )

    assert "20260809-runtime-entrypoint-attestation-v59" in attestation
    assert "CANONICAL_EARLY_WRITER_BOOTSTRAP_VERIFIED" in attestation
    assert "CANONICAL_BOT_SINGLE_IDENTITY_HANDOFF" in attestation
    assert "bot/canonical_broker_startup_convergence_v24.py" in attestation
    assert "bot/live_broker_profit_exit_convergence_v25.py" in attestation
    assert "bot/live_engine_profit_exit_convergence_v25.py" in attestation
    assert "bot/logging_format_guard_patch.py" in attestation
    assert "CANONICAL_BROKER_STARTUP_CONVERGENCE_V24_INSTALL_REQUESTED" in attestation
