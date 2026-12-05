"""Keep the CVE-2026-119586 not-affected evidence true: no image installs the sqlite3 CLI."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILES = ("Dockerfile", "Dockerfile.api", "Dockerfile.dashboard", "Dockerfile.gateway")
CLI_PACKAGE = re.compile(r"(?:apk\s+add|apt-get\s+install|apt\s+install)[^\n]*?(?<![\w-])(sqlite3?|sqlite-tools)(?![\w-])")


def test_no_dockerfile_installs_the_sqlite_cli():
    for name in DOCKERFILES:
        text = (ROOT / name).read_text().replace("\\\n", " ")
        assert not CLI_PACKAGE.search(text), f"{name} installs the sqlite3 CLI"


def test_vex_record_is_not_wired_into_scanners():
    vex = json.loads((ROOT / "docs/security/vex/CVE-2026-119586.openvex.json").read_text())
    assert [s["status"] for s in vex["statements"]] == ["not_affected"]
    assert vex["statements"][0]["justification"] == "vulnerable_code_not_present"
    for workflow in (ROOT / ".github/workflows").glob("*.y*ml"):
        text = workflow.read_text()
        assert "CVE-2026-119586" not in text and "openvex" not in text.lower(), workflow.name
