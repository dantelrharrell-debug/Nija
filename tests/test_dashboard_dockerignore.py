"""The dashboard-only build context re-includes exactly the cache modules it imports."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
ROOT_IGNORE = ROOT / ".dockerignore"
DASHBOARD_IGNORE = ROOT / "Dockerfile.dashboard.dockerignore"
REINCLUDED = ["!cache/__init__.py", "!cache/redis_client.py"]


def _rules(path):
    return [line for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def test_dashboard_ignore_is_root_ignore_plus_two_cache_modules():
    root, dashboard = _rules(ROOT_IGNORE), _rules(DASHBOARD_IGNORE)
    index = root.index("cache/")
    assert dashboard == root[: index + 1] + REINCLUDED + root[index + 1:]


def test_root_ignore_still_excludes_cache_for_other_images():
    root = _rules(ROOT_IGNORE)
    assert "cache/" in root
    assert not any(line.startswith("!cache") for line in root)


def test_dashboard_imports_only_reincluded_cache_modules():
    source = (ROOT / "founder_dashboard.py").read_text(encoding="utf-8")
    assert "from cache.redis_client import" in source
    assert sorted(p.name for p in (ROOT / "cache").glob("*.py")) == ["__init__.py", "redis_client.py"]


def test_only_dashboard_has_a_dockerfile_specific_ignore():
    assert sorted(p.name for p in ROOT.glob("Dockerfile*.dockerignore")) == ["Dockerfile.dashboard.dockerignore"]


def test_alpine_dashboard_candidate_carries_the_same_ignore(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import prepare_alpine_service_candidates as svc

    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(sys, "argv", ["prepare_alpine_service_candidates.py", "--output-dir", str(tmp_path)])
    svc.main()
    assert (tmp_path / "Dockerfile.dashboard.alpine.dockerignore").read_bytes() == DASHBOARD_IGNORE.read_bytes()
    assert not (tmp_path / "Dockerfile.api.alpine.dockerignore").exists()
    assert not (tmp_path / "Dockerfile.gateway.alpine.dockerignore").exists()
