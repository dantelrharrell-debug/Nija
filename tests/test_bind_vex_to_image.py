"""The build-time VEX binder only replaces the product digest of the reviewed template."""
import copy
import json
from pathlib import Path

import pytest

from scripts import validate_vex_image_binding as validator
from scripts.bind_vex_to_image import bind

TEMPLATE = json.loads(Path("docs/security/vex/CVE-2026-119586.openvex.json").read_text(encoding="utf-8"))
IMAGE = "sha256:" + "ab" * 32


def test_binds_exact_image_and_keeps_reviewed_statement():
    out = bind(TEMPLATE, IMAGE, "nija-alpine-main", "unit test", "2026-12-06T00:00:00Z")
    digest, version, arch = validator._vex_binding(out)
    assert (digest, version, arch) == (IMAGE, "3.54.1-r100", "x86_64")
    s, t = out["statements"][0], TEMPLATE["statements"][0]
    for field in ("vulnerability", "status", "justification"):
        assert s[field] == t[field]
    assert s["products"][0]["subcomponents"] == t["products"][0]["subcomponents"]
    assert out["statements"][0]["products"][0]["identifiers"]["purl"] == out["statements"][0]["products"][0]["@id"]


@pytest.mark.parametrize("image", ["sha256:short", "sha512:" + "a" * 64, IMAGE + "\n", ""])
def test_rejects_non_exact_image_ids(image):
    with pytest.raises(ValueError):
        bind(TEMPLATE, image, "nija-alpine-main", "t", "now")


@pytest.mark.parametrize("mutate", [
    lambda t: t["statements"][0].update(status="fixed"),
    lambda t: t["statements"][0].update(justification="inline_mitigations_already_exist"),
    lambda t: t["statements"][0]["vulnerability"].update(name="CVE-2026-0001"),
    lambda t: t["statements"].append(copy.deepcopy(t["statements"][0])),
    lambda t: t["statements"][0]["products"][0]["subcomponents"].append({"@id": "pkg:apk/alpine/zlib@1"}),
])
def test_refuses_a_changed_template(mutate):
    template = copy.deepcopy(TEMPLATE)
    mutate(template)
    with pytest.raises(ValueError):
        bind(template, IMAGE, "nija-alpine-main", "t", "now")


def test_binding_to_one_image_does_not_validate_another():
    out = bind(TEMPLATE, IMAGE, "nija-alpine-main", "t", "now")
    facts = {"installed": ("3.54.1-r100", "x86_64"), "library_sha256": "x", "cli_entries": [], "recover": False}
    result = validator.validate(out, "sha256:" + "cd" * 32, {"pkginfo": {"pkgver": ["3.54.1-r100"]}}, facts)
    assert result["binding_valid"] is False
    assert result["checks"]["product_digest_matches_scanned_image"] is False


def test_candidate_workflow_binds_and_retains_but_never_applies_the_draft():
    import yaml

    workflow = yaml.safe_load(Path(".github/workflows/kraken-alpine-runtime-candidate.yml").read_text(encoding="utf-8"))
    steps = [s for job in workflow["jobs"].values() for s in job["steps"]]
    names = [s.get("name", "") for s in steps]
    bind_step = next(s for s in steps if s.get("name", "").startswith("Bind a draft CVE-2026-119586 VEX"))
    assert "scripts/bind_vex_to_image.py" in bind_step["run"]
    assert "validate_vex_image_binding.py" in bind_step["run"]
    retain = next(s for s in steps if s.get("id") == "retain-image")
    assert 'docker save "$SCAN_IMAGE_ID"' in retain["run"]
    assert '"$manifest" == "$SCAN_IMAGE_ID"' in retain["run"]
    assert names.index(bind_step["name"]) < names.index("Scan the exact candidate with Grype")
    for step in steps:
        if "anchore/scan-action" in str(step.get("uses", "")) or "trivy" in step.get("name", "").lower():
            text = json.dumps(step)
            assert "vex" not in text.lower(), step.get("name")
    grype = next(s for s in steps if s.get("name") == "Scan the exact candidate with Grype")
    assert str(grype["with"]["fail-build"]).lower() == "true"
    assert grype["with"]["severity-cutoff"] == "high"
