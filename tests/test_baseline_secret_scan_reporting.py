"""Exercise real pinned secret enforcement without external provider verification."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/run_baseline_secret_scan.py"


def run_scan(
    root: Path, baseline: dict, source: str, extra_env: dict | None = None, *, dirty: bool = False,
    isolated_python: bool = False,
) -> tuple[subprocess.CompletedProcess, dict]:
    """Build a throwaway tracked repository and invoke the actual scan wrapper."""
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    baseline_path = root / ".secrets.baseline"
    original = json.dumps(baseline).encode()
    baseline_path.write_bytes(original)
    (root / "probe.py").write_text(source)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Synthetic test", "-c", "user.email=fixture@example.invalid",
         "commit", "-qm", "Synthetic scanner fixture"], cwd=root, check=True,
    )
    if dirty:
        (root / "probe.py").write_text(source + "\ncount = 13\n")
    report = root / "report.json"
    env = {key: value for key, value in os.environ.items() if key not in {"GITHUB_SHA", "GITHUB_EVENT_NAME"}}
    env.update(NIJA_DEFER_RUNTIME_SITE_HOOKS="1")
    env.update(extra_env or {})
    result = subprocess.run(
        [sys.executable, *(["-S"] if isolated_python else []), str(SCRIPT), "--report", str(report)], cwd=root,
        capture_output=True, text=True, timeout=30,
        env=env,
    )
    assert baseline_path.read_bytes() == original
    return result, json.loads(report.read_text())


@pytest.fixture
def baseline() -> dict:
    """Use a deterministic local detector; do not send fixture values to providers."""
    return {
        "version": "1.5.0",
        "plugins_used": [{"name": "KeywordDetector", "keyword_exclude": ""}],
        "filters_used": [{"path": "detect_secrets.filters.common.is_baseline_file",
                          "filename": ".secrets.baseline"}],
        "results": {},
    }


def test_clean_scan_passes_without_rewriting_baseline(tmp_path, baseline):
    result, report = run_scan(tmp_path, baseline, "count = 12\n")
    assert result.returncode == 0
    assert report["outcome"] == "clean"
    assert report["category_counts"] == {}
    assert report["tracked_file_count"] == 2


def test_report_identifies_the_actual_checked_out_commit_and_tree(tmp_path, baseline):
    result, report = run_scan(tmp_path, baseline, "count = 12\n", {"GITHUB_EVENT_NAME": "pull_request"})
    actual = subprocess.run(
        ["git", "rev-parse", "HEAD", "HEAD^{tree}"], cwd=tmp_path, check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    assert result.returncode == 0
    assert report["checked_out_commit"] == actual[0]
    assert report["checked_out_tree"] == actual[1]
    assert report["ci_event"] == "pull_request"


def test_ci_revision_mismatch_denies_even_a_clean_report(tmp_path, baseline):
    result, report = run_scan(tmp_path, baseline, "count = 12\n", {"GITHUB_SHA": "0" * 40})
    assert result.returncode == 2
    assert report["outcome"] == "scanner_error"


def test_dirty_tracked_files_cannot_claim_commit_identity(tmp_path, baseline):
    result, report = run_scan(tmp_path, baseline, "count = 12\n", dirty=True)
    assert result.returncode == 2
    assert report["outcome"] == "scanner_error"


def test_unknown_event_payload_is_not_exported(tmp_path, baseline):
    canary = "synthetic-private-event-payload"
    result, report = run_scan(tmp_path, baseline, "count = 12\n", {"GITHUB_EVENT_NAME": canary})
    assert result.returncode == 0
    assert report["ci_event"] is None
    assert canary not in json.dumps(report) + result.stdout + result.stderr


def test_new_candidate_blocks_without_disclosing_value_or_digest(tmp_path, baseline):
    candidate = secrets.token_hex(24)
    result, report = run_scan(tmp_path, baseline, f'password = "{candidate}"\n')
    assert result.returncode == 1
    assert report["outcome"] == "unbaselined_candidates"
    assert report["findings"] == [{"path": "probe.py", "line": 1, "type": "Secret Keyword"}]
    assert report["category_counts"] == {"Secret Keyword": 1}
    evidence = json.dumps(report) + result.stdout + result.stderr
    assert candidate not in evidence
    assert hashlib.sha1(candidate.encode(), usedforsecurity=False).hexdigest() not in evidence


def test_existing_baseline_identity_is_respected(tmp_path, baseline):
    candidate = secrets.token_hex(24)
    baseline["results"] = {"probe.py": [{
        "type": "Secret Keyword", "filename": "probe.py", "line_number": 1,
        "hashed_secret": hashlib.sha1(candidate.encode(), usedforsecurity=False).hexdigest(),
        "is_verified": False,
    }]}
    result, report = run_scan(tmp_path, baseline, f'password = "{candidate}"\n')
    assert result.returncode == 0
    assert report["findings"] == []


@pytest.mark.parametrize("with_candidate", [False, True])
def test_invalid_review_still_scans_and_never_passes(tmp_path, baseline, with_candidate):
    candidate = secrets.token_hex(24)
    baseline["reviewed_context_manifest"] = "absent.json"
    baseline["results"] = {"probe.py": [{
        "type": "Secret Keyword", "filename": "probe.py", "line_number": 1,
        "hashed_secret": hashlib.sha1(candidate.encode(), usedforsecurity=False).hexdigest(),
        "is_verified": False,
    }]}
    source = f'password = "{candidate}"\n' if with_candidate else "count = 12\n"
    result, report = run_scan(tmp_path, baseline, source)
    assert result.returncode == 2
    assert report["outcome"] == "reviewed_source_context_changed"
    assert report["scanner_exit_code"] == int(with_candidate)
    assert len(report["findings"]) == int(with_candidate)
    assert candidate not in json.dumps(report) + result.stdout + result.stderr


def test_line_number_drift_stays_nonzero_without_mutation(tmp_path, baseline):
    candidate = secrets.token_hex(24)
    baseline["results"] = {"probe.py": [{
        "type": "Secret Keyword", "filename": "probe.py", "line_number": 1,
        "hashed_secret": hashlib.sha1(candidate.encode(), usedforsecurity=False).hexdigest(),
        "is_verified": False,
    }]}
    result, report = run_scan(tmp_path, baseline, f'\npassword = "{candidate}"\n')
    assert result.returncode == 3
    assert report["outcome"] == "baseline_refresh_required"
    assert report["baseline_would_change"] is True
    assert report["baseline_refresh_diagnostics"] == {
        "locations": [{"path": "probe.py", "type": "Secret Keyword", "kind": "moved",
                       "before_line": 1, "after_line": 2}],
        "row_counts": {"before": 1, "after": 1},
        "row_metadata_changed": False,
    }
    evidence = json.dumps(report) + result.stdout + result.stderr
    assert "Baseline refresh location:" in result.stdout
    assert candidate not in evidence
    assert hashlib.sha1(candidate.encode(), usedforsecurity=False).hexdigest() not in evidence


def test_invalid_baseline_fails_closed_with_evidence(tmp_path, baseline):
    baseline["version"] = "unsupported"
    result, report = run_scan(tmp_path, baseline, "count = 12\n")
    assert result.returncode == 2
    assert report["outcome"] == "scanner_error"


def test_missing_scanner_dependency_still_writes_failing_value_free_report(tmp_path, baseline):
    """A failed CI dependency installation must retain evidence, never a green result."""
    result, report = run_scan(tmp_path, baseline, "count = 12\n", isolated_python=True)
    assert result.returncode == 2
    assert report["outcome"] == "scanner_error"
    assert report["exit_code"] == 2
    assert report["findings"] == []


def test_priority_review_queue_is_value_free_and_private_keys_first():
    from scripts.run_baseline_secret_scan import priority_review_locations

    findings = [
        {"path": "z.py", "line": 8, "type": "Secret Keyword"},
        {"path": "z.py", "line": 6, "type": "Basic Auth Credentials"},
        {"path": "b.py", "line": 4, "type": "Private Key"},
        {"path": "a.py", "line": 2, "type": "Private Key"},
    ]
    assert priority_review_locations(findings) == [
        {"path": "a.py", "line": 2, "type": "Private Key"},
        {"path": "b.py", "line": 4, "type": "Private Key"},
        {"path": "z.py", "line": 6, "type": "Basic Auth Credentials"},
    ]


def test_scan_keeps_priority_queue_empty_for_keyword_only(tmp_path, baseline):
    result, report = run_scan(tmp_path, baseline, 'password = "synthetic-marker"\\n')
    assert result.returncode == 1
    assert report["priority_review_locations"] == []
    assert report["category_counts"] == {"Secret Keyword": 1}


def test_security_workflow_keeps_secret_findings_blocking():
    """Baseline candidates still cause a hard failure and retain redacted evidence."""
    import yaml

    workflow = yaml.safe_load(
        (SCRIPT.parents[1] / ".github/workflows/security-scan.yml").read_text()
    )
    steps = workflow["jobs"]["secrets-scan"]["steps"]
    enforcement = next(step for step in steps if step["name"] == "Enforce baseline-aware scanning")
    evidence = next(step for step in steps if step["name"] == "Retain value-free secret scan evidence")
    assert "run_baseline_secret_scan.py" in enforcement["run"]
    assert enforcement["if"] == "always()"
    assert "detect-secrets --version" not in enforcement["run"]
    assert "continue-on-error" not in enforcement
    assert "|| true" not in enforcement["run"]
    assert evidence["if"] == "always()"
    assert evidence["with"]["path"] == "secret-scan-report.json"
    regression = next(step for step in steps if step["name"] == "Validate baseline reporting regressions")
    assert steps.index(regression) < steps.index(enforcement) < steps.index(evidence)
    assert "continue-on-error" not in workflow["jobs"]["secrets-scan"]
    assert "continue-on-error" not in regression


def test_precommit_failure_propagates_and_reports_real_outcome():
    """A failed hook build must fail CI instead of yielding a green job."""
    import yaml

    workflow = yaml.safe_load(
        (SCRIPT.parents[1] / ".github/workflows/security-scan.yml").read_text()
    )
    job = workflow["jobs"]["pre-commit-checks"]
    steps = job["steps"]
    setup = next(step for step in steps if step["name"] == "Set up compatible Go for existing hooks")
    assert setup["with"]["go-version"] == "1.24.x"
    assert setup["with"]["cache"] is False
    run = next(step for step in steps if step["name"] == "Run pre-commit on all files")
    assert run["id"] == "precommit"
    assert run["run"] == "python -S scripts/run_precommit_validation.py --report pre-commit-report.json"
    from scripts.run_precommit_validation import COMMAND
    assert COMMAND == ["pre-commit", "run", "--all-files", "--show-diff-on-failure"]
    assert "continue-on-error" not in job
    assert all("continue-on-error" not in step for step in steps)
    assert "|| true" not in run["run"]
    regression = next(step for step in steps if step["name"] == "Test pre-commit enforcement diagnostics")
    assert "test_precommit_validation_report.py" in regression["run"]
    assert steps.index(regression) < steps.index(run)
    upload = next(step for step in steps if step["name"] == "Upload pre-commit report")
    assert upload["if"] == "always()"

    assert upload["with"]["path"] == "pre-commit-report.json"
    assert upload["with"]["if-no-files-found"] == "error"

    from scripts.run_precommit_validation import HOOKS
    config = yaml.safe_load((SCRIPT.parents[1] / ".pre-commit-config.yaml").read_text())
    for repository in config["repos"]:
        for hook in repository["hooks"]:
            if "name" in hook:
                assert HOOKS.get(hook["name"]) == hook["id"]


def test_removed_baseline_identity_stays_nonzero_and_reports_only_location(tmp_path, baseline):
    candidate = secrets.token_hex(24)
    fingerprint = hashlib.sha1(candidate.encode(), usedforsecurity=False).hexdigest()
    baseline["results"] = {"probe.py": [{
        "type": "Secret Keyword", "filename": "probe.py", "line_number": 1,
        "hashed_secret": fingerprint, "is_verified": False,
    }]}
    result, report = run_scan(tmp_path, baseline, "count = 12\n")
    assert result.returncode == 3
    assert report["outcome"] == "baseline_refresh_required"
    assert report["baseline_would_change"] is True
    assert report["baseline_refresh_diagnostics"] == {
        "locations": [{"path": "probe.py", "type": "Secret Keyword", "kind": "removed",
                       "before_line": 1, "after_line": None}],
        "row_counts": {"before": 1, "after": 0},
        "row_metadata_changed": False,
    }
    evidence = json.dumps(report) + result.stdout + result.stderr
    assert candidate not in evidence
    assert fingerprint not in evidence


def test_refresh_diagnostic_does_not_export_row_metadata():
    from scripts.run_baseline_secret_scan import baseline_refresh_diagnostics

    canary = secrets.token_hex(24)
    row = {"type": "Secret Keyword", "filename": "probe.py", "line_number": 1,
           "hashed_secret": hashlib.sha1(canary.encode(), usedforsecurity=False).hexdigest(),
           "is_verified": False}
    before = {"results": {"probe.py": [row]}}
    after = {"results": {"probe.py": [{**row, "private_note": canary}]}}
    diagnostic = baseline_refresh_diagnostics(before, after)
    assert diagnostic == {
        "locations": [],
        "row_counts": {"before": 1, "after": 1},
        "row_metadata_changed": True,
    }
    assert canary not in json.dumps(diagnostic)
    assert row["hashed_secret"] not in json.dumps(diagnostic)
    assert "private_note" not in json.dumps(diagnostic)


def test_refresh_diagnostic_rejects_duplicate_identities():
    from scripts.run_baseline_secret_scan import baseline_refresh_diagnostics

    row = {"type": "Secret Keyword", "filename": "probe.py", "line_number": 1,
           "hashed_secret": hashlib.sha1(b"synthetic", usedforsecurity=False).hexdigest()}
    with pytest.raises(ValueError, match="duplicate_baseline_identity"):
        baseline_refresh_diagnostics(
            {"results": {"probe.py": [row, {**row, "line_number": 2}]}},
            {"results": {"probe.py": [row]}},
        )
