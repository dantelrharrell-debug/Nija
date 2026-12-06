"""Regression coverage for release scan evidence without invoking a scanner."""
import json

import pytest

from scripts.verify_container_scan_reports import main, verify

ID = "sha256:" + "1" * 64
OTHER_ID = "sha256:" + "2" * 64
COMMIT = "a" * 40
EXPECTED = (COMMIT, "Dockerfile", ID)


def report(name, results):
    return {
        "version": "2.1.0",
        "runs": [{"tool": {"driver": {"name": name, "version": "test"}}, "results": results}],
    }


@pytest.fixture
def reports(tmp_path):
    paths = [tmp_path / name for name in ("target.txt", "trivy.sarif", "grype.sarif")]
    target, trivy, grype = paths
    target.write_text(
        f"commit={COMMIT}\ndockerfile=Dockerfile\nlocal_image_id={ID}\n"
        "local_image_id_kind=config\n"
        f"build_config_digest={ID}\nbuild_manifest_digest={ID}\n"
    )
    trivy_data = report("Trivy", [{"ruleId": "example"}])
    trivy_data["runs"][0]["properties"] = {"imageName": ID, "imageID": ID}
    trivy.write_text(json.dumps(trivy_data))
    grype.write_text(json.dumps(report("grype", [finding(ID)])))
    return paths


def finding(digest):
    return {"locations": [{"logicalLocations": [{"fullyQualifiedName": digest + "@/bin/tool"}]}]}


def test_binds_reports_and_preserves_findings(reports):
    result = verify(*reports, *EXPECTED)
    assert result["commit"] == COMMIT
    assert result["dockerfile"] == "Dockerfile"
    assert result["build_config_digest"] == result["build_manifest_digest"] == ID
    assert result["image_id"] == ID
    assert result["trivy"]["findings"] == result["grype"]["findings"] == 1
    assert result["grype"]["image_binding"] == "finding_locations"


def test_clean_grype_report_does_not_claim_binding_beyond_workflow(reports):
    reports[2].write_text(json.dumps(report("grype", [])))
    assert verify(*reports, *EXPECTED)["grype"]["image_binding"] == "workflow_target_only"


@pytest.mark.parametrize("index", [1, 2])
def test_denies_missing_or_empty_report(reports, index):
    reports[index].unlink()
    assert main([*reports, *EXPECTED]) == 1
    reports[index].write_text("{}")
    assert main([*reports, *EXPECTED]) == 1


def test_denies_unrelated_grype_image(reports):
    reports[2].write_text(json.dumps(report("grype", [finding(OTHER_ID)])))
    assert main([*reports, *EXPECTED]) == 1


def test_denies_unrelated_trivy_image(reports):
    value = json.loads(reports[1].read_text())
    value["runs"][0]["properties"]["imageName"] = OTHER_ID
    reports[1].write_text(json.dumps(value))
    assert main([*reports, *EXPECTED]) == 1


def test_denies_duplicate_sarif_keys(reports):
    reports[2].write_text('{"version":"2.0","version":"2.1.0","runs":[]}')
    assert main([*reports, *EXPECTED]) == 1


@pytest.mark.parametrize(
    "expected",
    [("b" * 40, "Dockerfile", ID), (COMMIT, "Dockerfile.api", ID), (COMMIT, "Dockerfile", OTHER_ID)],
)
def test_requires_current_ci_scope(reports, expected):
    with pytest.raises(ValueError, match="target identity"):
        verify(*reports, *expected)


def test_accepts_image_id_from_oci_export_when_recorded(reports):
    target = reports[0]
    target.write_text(target.read_text().replace("kind=config", "kind=export_target").replace(
        f"build_config_digest={ID}", f"build_config_digest={OTHER_ID}"
    ))
    assert verify(*reports, *EXPECTED)["build_config_digest"] == OTHER_ID


def test_rejects_inconsistent_image_id_kind(reports):
    target = reports[0]
    target.write_text(target.read_text().replace(f"build_config_digest={ID}", f"build_config_digest={OTHER_ID}"))
    with pytest.raises(ValueError, match="target identity"):
        verify(*reports, *EXPECTED)
