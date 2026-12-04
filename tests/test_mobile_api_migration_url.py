"""Run the real Alembic environment with synthetic encoded URLs."""
import os
from pathlib import Path
import subprocess
import sysconfig
from urllib.parse import quote

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("sample", ["sample-value", "sample@" + "%value"])
def test_initial_revision_can_render_with_encoded_database_url(sample):
    # Offline SQL generation exercises env.py without contacting any database.
    url = f"postgresql://qa:{quote(sample, safe='')}@127.0.0.1/qa"
    result = subprocess.run(
        [str(Path(sysconfig.get_path("scripts")) / "alembic"), "upgrade", "001_initial", "--sql"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url, "NIJA_DEFER_RUNTIME_SITE_HOOKS": "1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr.replace(url, "<synthetic database URL>")
    assert "CREATE TABLE users" in result.stdout
    assert "INSERT INTO alembic_version" in result.stdout
