"""Isolated Alpine service candidates keep production recipes and fail on drift."""

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import prepare_alpine_service_candidates as svc  # noqa: E402

SERVICES = ("Dockerfile.api", "Dockerfile.dashboard", "Dockerfile.gateway")


@pytest.fixture(scope="module")
def deps_stage():
    return svc.dependency_stage((ROOT / "Dockerfile").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", SERVICES)
def test_candidate_preserves_runtime_contract(name, deps_stage):
    source = (ROOT / name).read_text(encoding="utf-8")
    candidate = svc.prepare_service_candidate(name, source, deps_stage)
    assert "ARG PYTHON_BASE=" + svc.PYTHON_BASE in candidate
    assert deps_stage in candidate
    for token in ("apt-get", "dpkg-query", "useradd", "groupadd", "/opt/venv/bin/python", "setuptools==84.1.0"):
        assert token not in candidate
    for line in source.splitlines():
        if line.startswith(("CMD ", "ENTRYPOINT ", "EXPOSE ", "USER ", "HEALTHCHECK ", "ENV ", "COPY . .")):
            assert line in candidate
    final = candidate.rsplit("\nFROM ${PYTHON_BASE}\n", 1)[1]
    assert "find_spec('pip') is None and u.find_spec('setuptools') is None" in final
    assert "sqlite" not in final.lower()


@pytest.mark.parametrize("name", SERVICES)
def test_candidate_rejects_unreviewed_recipe(name, deps_stage):
    source = (ROOT / name).read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        svc.prepare_service_candidate(name, source.replace("apt-get upgrade -y", "apt-get upgrade -yq", 1),
                                      deps_stage)
    with pytest.raises(ValueError):
        svc.prepare_service_candidate(name, source.replace('"setuptools==84.1.0"', '"setuptools"', 1), deps_stage)


def test_production_recipes_still_use_reviewed_debian_base():
    for name in ("Dockerfile",) + SERVICES:
        assert "python:3.11-slim-trixie@sha256:" in (ROOT / name).read_text(encoding="utf-8")
