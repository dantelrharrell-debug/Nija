"""Protect the mobile startup's ordered and fail-closed migration contract."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_migration_plan_accepts_only_known_history():
    # Use isolated imports just as the container entrypoint does.
    checks = """
import runpy
m = runpy.run_path('scripts/prepare_mobile_schema.py')
plan = m['upgrade_plan']
assert plan(set(), False) == ('001_initial', 'add_education_mode', 'mobile_schema_merge')
assert plan({'001_initial'}, True) == ('add_education_mode', 'mobile_schema_merge')
assert plan({'001_initial', 'add_education_mode'}, True) == ('mobile_schema_merge',)
assert plan({'mobile_schema_merge'}, True) == ()
for heads in (set(), {'add_education_mode'}, {'unknown'}):
    try:
        plan(heads, True)
    except m['SchemaReviewRequired']:
        continue
    raise AssertionError('Unsafe database revision accepted')
"""
    subprocess.run([sys.executable, "-I", "-c", checks], cwd=ROOT, check=True, timeout=30)


def test_image_build_requires_allowlisted_migration_files():
    ignored = (ROOT / ".dockerignore").read_text().splitlines()
    dockerfile = (ROOT / "Dockerfile.api").read_text()
    required = (
        "alembic/env.py", "alembic/versions/001_initial.py",
        "alembic/versions/add_education_mode.py", "alembic/versions/mobile_schema_merge.py",
        "scripts/prepare_mobile_schema.py",
    )
    assert "alembic/**" in ignored
    assert "alembic/versions/**" in ignored
    for name in required:
        assert (ROOT / name).is_file()
        assert f"!{name}" in ignored
        assert f"test -r {name}" in dockerfile
    assert "alembic.ini" not in ignored
    assert "test -r alembic.ini" in dockerfile
    assert "!alembic/__init__.py" not in ignored


def test_entrypoint_cannot_continue_after_schema_failure():
    entrypoint = (ROOT / "docker-entrypoint.sh").read_text()
    assert "set -e" in entrypoint
    assert "python -I scripts/prepare_mobile_schema.py\n" in entrypoint
    assert entrypoint.index("prepare_mobile_schema.py") < entrypoint.index('exec "$@"')
    assert "init_database.py" not in entrypoint


def test_compose_database_starts_empty_for_versioned_preparation():
    # init.sql would create unversioned tables that the guarded startup must refuse.
    compose = (ROOT / "docker-compose.yml").read_text()
    assert "init.sql" not in compose


def test_empty_database_head_upgrade_tolerates_branch_order():
    education = (ROOT / "alembic/versions/add_education_mode.py").read_text()
    merge = (ROOT / "alembic/versions/mobile_schema_merge.py").read_text()
    assert "ALTER TABLE IF EXISTS users" in education
    assert "inspect(" not in education + merge  # offline --sql cannot reflect
    assert "down_revision = None" in education
    assert 'down_revision = ("001_initial", "add_education_mode")' in merge
    assert "ADD COLUMN IF NOT EXISTS education_mode" in merge
