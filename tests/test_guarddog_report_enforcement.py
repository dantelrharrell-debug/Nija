"""Exercise incomplete scan rejection and privacy using synthetic reports."""
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("guarddog_check", ROOT / "scripts/check_guarddog_report.py")
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)


@pytest.fixture
def requirements(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text("Example_Package[extra]==1.2.3 # pinned\nother==4.0\n")
    return path


def row(name="example-package", version="1.2.3", **updates):
    result = {"issues": 0, "errors": {}, "results": {}, "risks": [], "package_version": version}
    result.update(updates)
    return {"dependency": name, "version": version, "result": result}


def report(tmp_path, data):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(data))
    return path


def test_clean_complete_report_passes(tmp_path, requirements):
    data = [row(), row("other", "4.0")]
    assert checker.check_report(report(tmp_path, data), 0, requirements) == 0


@pytest.mark.parametrize("updates,status,expected", [
    ({}, 0, 0),
    ({"errors": {"scanner": "private detail"}}, 0, 2),
    ({"issues": 1}, 0, 1),
    ({"package": "another.whl"}, 0, 2),
    ({"results": {}}, 0, 2),
    ({"risks": [{"private": "private detail"}]}, 0, 2),
    ({}, 124, 124),
])
def test_exact_wheel_report_preserves_failures(tmp_path, capsys, updates, status, expected):
    wheel = tmp_path / "example-1.2.3-py3-none-any.whl"
    data = {"package": str(wheel), "issues": 0, "errors": {},
            "results": {"capability-filesystem-read": []}, "risks": []}
    data.update(updates)
    assert checker.check_wheel_report(report(tmp_path, data), status, wheel) == expected
    assert "private detail" not in capsys.readouterr().out


@pytest.mark.parametrize("status", [1, 2, 42, 124, 137, 183])
def test_scanner_exit_is_preserved(tmp_path, requirements, status):
    path = report(tmp_path, [row(), row("other", "4.0")])
    assert checker.check_report(path, status, requirements) == status


def test_errors_and_payloads_stay_private(tmp_path, requirements, capsys):
    sentinel = "synthetic-private-scanner-payload"
    data = [row(errors={sentinel: sentinel}), row("other", "4.0")]
    assert checker.check_report(report(tmp_path, data), 0, requirements) == 2
    assert sentinel not in capsys.readouterr().out


def test_findings_stay_blocked_and_summary_has_no_code(tmp_path, requirements, capsys):
    sentinel = "synthetic-private-scanner-payload"
    data = [row(issues=1, results={"capability-process-spawn": [{"code": sentinel}]}), row("other", "4.0")]
    assert checker.check_report(report(tmp_path, data), 0, requirements) == 1
    output = capsys.readouterr().out
    assert "package=example-package findings=1" in output
    assert "rules=capability-process-spawn" in output
    assert sentinel not in output


@pytest.mark.parametrize("data", [[], {}, [None], [{"result": {}}],
    [row(issues=True)], [row(issues=-1)], [row(errors=[])],
    [row(results=[])], [row(risks={})], [row(package_version="substituted")], [row(results={"bundled_binary": False})], [row(results={"invalid rule": []})]])
def test_empty_or_invalid_reports_deny(tmp_path, requirements, data):
    assert checker.check_report(report(tmp_path, data), 0, requirements) == 2


@pytest.mark.parametrize("data", [
    [row()],
    [row(), row()],
    [row(), row("Example.Package")],
    [row(), row("other", "5.0")],
    [row(), row("substitute", "4.0")],
    [row(), row("other", "4.0"), row("unexpected", "2.0")],
])
def test_incomplete_duplicate_wrong_version_or_substituted_packages_deny(tmp_path, requirements, data):
    assert checker.check_report(report(tmp_path, data), 0, requirements) == 2


@pytest.mark.parametrize("updates", [
    {"results": {"threat-filesystem-read": [{"code": "synthetic"}]}},
    {"risks": [{"synthetic": "risk"}]},
])
def test_zero_issue_count_cannot_hide_findings(tmp_path, requirements, updates):
    data = [row(**updates), row("other", "4.0")]
    assert checker.check_report(report(tmp_path, data), 0, requirements) == 2


@pytest.mark.parametrize("contents", ["", "-r other.txt", "example>=1", "example==1; python_version>'3'",
    "example==1\nExample==1", "https://example.invalid/a.whl"])
def test_unsupported_requirement_contract_denies(tmp_path, requirements, contents):
    requirements.write_text(contents)
    assert checker.check_report(report(tmp_path, [row()]), 0, requirements) == 2


def test_timeout_preserves_failure_with_partial_report(tmp_path, requirements):
    path = tmp_path / "report.json"
    path.write_text('[{"dependency":"example-package"')
    assert checker.check_report(path, 124, requirements) == 124


def test_missing_truncated_and_duplicate_json_keys_deny(tmp_path, requirements):
    path = tmp_path / "missing.json"
    assert checker.check_report(path, 0, requirements) == 2
    path.write_text('{"synthetic_truncated":')
    assert checker.check_report(path, 0, requirements) == 2
    path.write_text('[{"dependency":"example-package","dependency":"other"}]')
    assert checker.check_report(path, 0, requirements) == 2


@pytest.mark.parametrize("status", [-1, 256, True, "0"])
def test_invalid_scanner_status_denies(tmp_path, requirements, status):
    assert checker.check_report(report(tmp_path, [row(), row("other", "4.0")]), status, requirements) == 2


def test_all_ci_requirement_files_are_supported():
    for filename in (
        "requirements.txt",
        "requirements-billing.txt",
        "requirements-member-broker.txt",
        "requirements-notebooks.txt",
    ):
        assert checker.required_packages(ROOT / filename)


def test_notebook_dependencies_remain_pinned_and_scanned_outside_runtime():
    runtime = checker.required_packages(ROOT / "requirements.txt")
    notebooks = checker.required_packages(ROOT / "requirements-notebooks.txt")
    notebook_packages = {
        "gitpython", "gitdb", "smmap", "bleach", "defusedxml", "mistune", "pygments",
        "tinycss2", "tornado", "webencodings",
    }
    assert notebook_packages.isdisjoint(runtime)
    assert notebook_packages <= notebooks.keys()


def test_workflow_preserves_status_and_requires_coverage():
    workflow = yaml.safe_load((ROOT / ".github/workflows/artifact-scanning.yml").read_text())
    job = workflow["jobs"]["python-package-scan"]
    assert job["env"]["NIJA_DEFER_RUNTIME_SITE_HOOKS"] == "1"
    step = next(s for s in job["steps"] if s.get("name") == "Scan for malicious packages with PyPI Guardian")
    assert job["strategy"]["max-parallel"] == 1
    assert "requirements-notebooks.txt" in job["strategy"]["matrix"]["requirements"]
    assert step["env"]["GUARDDOG_PARALLELISM"] == "1"
    assert "guarddog==3.2.0" in step["run"]
    assert "timeout --kill-after=30s 45m" in step["run"]
    assert 'else\n    guarddog_status=$?\n  fi' in step["run"]
    # Only the dedicated transient status is retried; everything else ends the
    # loop and the final checker status is always enforced.
    assert 'if [ "$check_status" -ne 75 ]; then\n    exit "$check_status"' in step["run"]
    assert 'if [ "$attempt" -ge 3 ]; then\n    exit "$check_status"' in step["run"]
    assert "||" not in step["run"]
    assert job["timeout-minutes"] == 165
    assert 'guarddog-attempts/attempt-${attempt}.json' in step["run"]
    assert 'guarddog-report.json "$guarddog_status" "${{ matrix.requirements }}"' in step["run"]
    assert "--no-sandbox" not in step["run"]
    assert "continue-on-error" not in step


THROTTLED = {"repository_integration_mismatch": "HTTP 429 Too Many Requests"}


@pytest.mark.parametrize("status", [0, 1, 2, 5, 124])
def test_findings_are_never_retryable(tmp_path, requirements, status):
    data = [row(issues=1, results={"typosquatting": "x"}, errors=THROTTLED), row("other", "4.0")]
    result = checker.check_report(report(tmp_path, data), status, requirements)
    assert result != checker.RETRYABLE and result != 0


@pytest.mark.parametrize("status", [0, 1, 2, 124])
def test_complete_clean_report_with_only_throttling_is_retryable(tmp_path, requirements, status):
    timeout = {"npm_install_script": "socket read timed out"}
    data = [row(errors=THROTTLED), row("other", "4.0", errors=timeout)]
    assert checker.check_report(report(tmp_path, data), status, requirements) == checker.RETRYABLE


def test_non_transient_error_is_not_retryable(tmp_path, requirements):
    data = [row(errors=THROTTLED), row("other", "4.0", errors={"scanner": "parse failure"})]
    assert checker.check_report(report(tmp_path, data), 0, requirements) == 2
    assert checker.check_report(report(tmp_path, data), 3, requirements) == 3


def test_incomplete_report_with_throttling_is_not_retryable(tmp_path, requirements):
    data = [row(errors=THROTTLED)]
    assert checker.check_report(report(tmp_path, data), 124, requirements) == 124
    assert checker.check_report(report(tmp_path, data), 0, requirements) == 2


def _download_throttled(name="example-package", version="1.2.3"):
    errors = {"download-package": "Received status code: 429 from PyPI"}
    return {"dependency": name, "version": version, "result": {"issues": 0, "errors": errors}}


def test_throttled_download_row_is_retryable_but_never_passes(tmp_path, requirements):
    data = [_download_throttled(), row("other", "4.0")]
    for status in (0, 1, 2):
        assert checker.check_report(report(tmp_path, data), status, requirements) == checker.RETRYABLE


def test_throttled_download_row_with_findings_elsewhere_is_final(tmp_path, requirements):
    data = [_download_throttled(), row("other", "4.0", issues=1, results={"typosquatting": "x"})]
    assert checker.check_report(report(tmp_path, data), 1, requirements) == 1


def test_non_transient_download_error_or_wrong_version_denies(tmp_path, requirements):
    bad = _download_throttled()
    bad["result"]["errors"] = {"download-package": "archive corrupt"}
    assert checker.check_report(report(tmp_path, [bad, row("other", "4.0")]), 0, requirements) == 2
    wrong = _download_throttled(version="9.9")
    assert checker.check_report(report(tmp_path, [wrong, row("other", "4.0")]), 0, requirements) == 2


def test_missing_package_row_is_not_retryable(tmp_path, requirements):
    assert checker.check_report(report(tmp_path, [row("other", "4.0")]), 0, requirements) == 2
