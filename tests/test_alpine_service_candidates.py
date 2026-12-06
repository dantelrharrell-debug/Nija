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
    assert svc._SQLITE_INSTALL in final
    assert final.index(svc._SQLITE_INSTALL) > final.index("RUN apk upgrade --no-cache && apk add --no-cache")
    assert candidate.count(svc._SQLITE_START) == 1
    assert "nija-sqlite-ci-key" not in final


def test_candidate_refuses_missing_sqlite_backport(deps_stage):
    source = (ROOT / "Dockerfile.api").read_text(encoding="utf-8")
    without = svc._DEPS_START + deps_stage.split(svc._DEPS_START, 1)[1]
    with pytest.raises(ValueError):
        svc.prepare_service_candidate("Dockerfile.api", source, without)


@pytest.mark.parametrize("name", SERVICES)
def test_candidate_matches_locally_built_r100_recipe(name, deps_stage):
    """The generator reproduces the recipes whose images passed health and hostile-schema tests."""
    built = ROOT / "docs" / "security" / "alpine-r100" / (name + ".alpine-r100")
    candidate = svc.prepare_service_candidate(name, (ROOT / name).read_text(encoding="utf-8"), deps_stage)
    assert candidate == built.read_text(encoding="utf-8")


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
