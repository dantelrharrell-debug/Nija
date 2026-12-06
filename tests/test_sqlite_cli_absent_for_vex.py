"""Keep the CVE-2026-119586 not-affected evidence true: no image installs the sqlite3 CLI."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILES = ("Dockerfile", "Dockerfile.api", "Dockerfile.dashboard", "Dockerfile.gateway")
EVIDENCE_ONLY_VEX_LINES = {
    "- name: Record whether the CVE-2026-119586 VEX record binds this exact image",
    "- name: Bind a draft CVE-2026-119586 VEX record to this exact scanned image",
    "--template docs/security/vex/CVE-2026-119586.openvex.json \\",
    '--output "$evidence/vex-build-bound-draft.openvex.json"',
    '--vex "$evidence/vex-build-bound-draft.openvex.json" \\',
}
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
        for line in text.splitlines():
            if "CVE-2026-119586" in line or "openvex" in line.lower():
                # Only the evidence-only binder and binding validator may read the record.
                assert workflow.name == "kraken-alpine-runtime-candidate.yml", workflow.name
                assert ("--vex docs/security/vex/CVE-2026-119586.openvex.json" in line
                        or line.strip() in EVIDENCE_ONLY_VEX_LINES), line
        for scanner in ("trivy", "grype"):
            for line in text.splitlines():
                if scanner in line.lower():
                    assert "vex" not in line.lower(), (workflow.name, line)


def test_vex_products_are_bound_to_one_exact_image_and_package():
    vex = json.loads((ROOT / "docs/security/vex/CVE-2026-119586.openvex.json").read_text())
    (statement,) = vex["statements"]
    (product,) = statement["products"]
    assert re.fullmatch(r"pkg:oci/[a-z0-9-]+@sha256%3A[0-9a-f]{64}\?arch=amd64", product["@id"])
    (sub,) = product["subcomponents"]
    assert sub["@id"] == "pkg:apk/alpine/sqlite-libs@3.54.1-r100?arch=x86_64"
    assert "sqlite-libs 3.54.1-r100 x86_64 apk" in statement["impact_statement"]
    assert "debian" not in json.dumps(vex).lower().replace("debian base", "")
