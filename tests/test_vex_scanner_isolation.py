"""Adversarial tests for the YAML-aware, per-step VEX/scanner isolation guard."""
import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WF = ".github/workflows/kraken-alpine-runtime-candidate.yml"
spec = importlib.util.spec_from_file_location("vexguard", ROOT / "scripts/check_vex_scanner_isolation.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

GRYPE_STEP = """      - name: Scan the exact candidate with Grype
        if: ${{ !cancelled() && steps.scan-target.outcome == 'success' }}
        uses: anchore/scan-action@e1165082ffb1fe366ebaf02d8526e7c4989ea9d2
        id: grype-scan
        with:
          image: docker:${{ steps.scan-target.outputs.id }}
          fail-build: true
          severity-cutoff: high
          cache-db: false
"""
BIND_TAIL = '          echo "vex_build_bound_exit=$status"\n'


@pytest.fixture()
def repo(tmp_path):
    for rel in (WF, ".github/workflows/artifact-scanning.yml", "scripts/run_trivy_scan.sh",
                "scripts/install_pinned_trivy.sh", "docs/security/vex/pinned-candidate-workflow-steps.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tmp_path / rel)
    return tmp_path


def _mutate(repo, old, new, rel=WF, count=1):
    path = repo / rel
    text = path.read_text()
    assert text.count(old) >= 1, old
    path.write_text(text.replace(old, new, count))
    return guard.violations(repo)


def test_real_repository_is_clean():
    assert guard.violations(ROOT) == []


def test_unmodified_copy_is_clean(repo):
    assert guard.violations(repo) == []


def test_claude_w1_continuation_line_grype_command_is_refused(repo):
    """The exact bypass reported for 3a002879: the --vex argument sits on its own continuation line."""
    added = ('      - name: Extra scan\n        run: |\n          grype "docker:$SCAN_IMAGE_ID" --fail-on high \\\n'
             '            --vex "$evidence/vex-build-bound-draft.openvex.json" \\\n            -o json\n')
    found = _mutate(repo, GRYPE_STEP, GRYPE_STEP + added)
    assert any("VEX referenced outside" in v for v in found)
    assert any("unpinned scanner step" in v for v in found)


@pytest.mark.parametrize("old,new,expect", [
    ("          cache-db: false\n", "          cache-db: false\n          vex: draft.openvex.json\n", "changed"),
    ("          fail-build: true\n          severity-cutoff: high\n          cache-db: false\n",
     "          fail-build: false\n          severity-cutoff: high\n          cache-db: false\n", "fail-build"),
    ("          severity-cutoff: high\n          cache-db: false\n",
     "          severity-cutoff: critical\n          cache-db: false\n", "severity cutoff"),
    ("        id: grype-scan\n        with:\n",
     "        id: grype-scan\n        env:\n          GRYPE_VEX_DOCUMENTS: d.json\n        with:\n", "VEX referenced"),
])
def test_grype_step_tampering_is_refused(repo, old, new, expect):
    found = _mutate(repo, old, new)
    assert any(expect in v for v in found), found


def test_trivy_vex_flag_on_continuation_line_is_refused(repo):
    found = _mutate(repo, '--severity HIGH,CRITICAL "$SCAN_IMAGE_ID"',
                    '--severity HIGH,CRITICAL \\\n            --vex "$evidence/x.json" "$SCAN_IMAGE_ID"')
    assert any("VEX referenced outside" in v for v in found)
    assert any("candidate scanner step changed" in v for v in found)


def test_job_and_workflow_level_vex_env_is_refused(repo):
    found = _mutate(repo, "    runs-on: ubuntu-24.04\n",
                    "    runs-on: ubuntu-24.04\n    env:\n      TRIVY_VEX: /tmp/d.json\n")
    assert any("job-level env" in v for v in found)
    found = _mutate(repo, "permissions:\n  contents: read\n",
                    "env:\n  GRYPE_VEX_DOCUMENTS: d.json\npermissions:\n  contents: read\n")
    assert any("workflow-level env" in v for v in found)


@pytest.mark.parametrize("line,expect", [
    ('          echo "GRYPE_VEX_DOCUMENTS=$evidence/vex-build-bound-draft.openvex.json" >> "$GITHUB_ENV"\n',
     "GITHUB_ENV"),
    ('          cp "$evidence/vex-build-bound-draft.openvex.json" .grype.yaml\n', "forbidden construct"),
    ('          grype "docker:$SCAN_IMAGE_ID" --vex "$evidence/vex-build-bound-draft.openvex.json"\n',
     "references a scanner"),
    ('          cat "$evidence/vex-build-bound-draft.openvex.json" > /tmp/v.json\n', "not an allowed"),
    ('          python3 scripts/bind_vex_to_image.py --output vex.json; trivy image x\n', "not an allowed"),
])
def test_evidence_step_cannot_hand_the_draft_to_a_scanner(repo, line, expect):
    found = _mutate(repo, BIND_TAIL, BIND_TAIL + line)
    assert any(expect in v for v in found), found
    assert any("evidence step changed" in v for v in found)


def test_scanner_step_renamed_to_an_evidence_name_is_refused(repo):
    found = _mutate(repo, "      - name: Scan the exact candidate with Grype\n",
                    "      - name: Bind a draft CVE-2026-119586 VEX record to this exact scanned image\n")
    assert any("must appear exactly once" in v for v in found)
    assert any("keys beyond" in v for v in found)


def test_duplicate_run_key_and_yaml_alias_are_refused(repo):
    found = _mutate(repo, BIND_TAIL, BIND_TAIL + "        run: grype x --vex d.json\n")
    assert any("unparseable YAML" in v for v in found)
    text = (ROOT / WF).read_text().replace(
        "permissions:\n  contents: read\n", "x-common: &vexenv\n  GRYPE_VEX_DOCUMENTS: d.json\n"
        "permissions:\n  contents: read\n").replace(
        "        id: grype-scan\n        with:\n", "        id: grype-scan\n        env: *vexenv\n        with:\n")
    (repo / WF).write_text(text)
    found = guard.violations(repo)
    assert any("VEX referenced outside" in v for v in found)
    assert any("workflow-level x-common" in v for v in found)


def test_folded_scalar_scanner_command_is_refused(repo):
    found = _mutate(repo, GRYPE_STEP, GRYPE_STEP + "      - name: Folded\n        run: >\n          grype x\n"
                    "          --vex d.json\n")
    assert any("VEX referenced outside" in v for v in found)


def test_other_workflow_and_artifact_scanning_cannot_reference_vex(repo):
    found = _mutate(repo, "        cache-db: false\n", "        cache-db: false\n        vex: d.json\n",
                    rel=".github/workflows/artifact-scanning.yml")
    assert any("artifact-scanning.yml" in v and "VEX referenced outside" in v for v in found)
    assert any("unreviewed inputs" in v for v in found)


def test_composite_action_and_implicit_configs_are_checked(repo):
    action = repo / ".github/actions/scan/action.yml"
    action.parent.mkdir(parents=True)
    action.write_text("runs:\n  using: composite\n  steps:\n    - run: grype x --vex d.json\n      shell: bash\n")
    assert any("actions/scan/action.yml" in v for v in guard.violations(repo))
    action.unlink()
    (repo / ".grype.yaml").write_text("vex-documents:\n  - d.json\n")
    (repo / ".trivyignore").write_text("CVE-2026-119586\n")
    found = guard.violations(repo)
    assert any(v.startswith(".grype.yaml") for v in found)
    assert any(v.startswith(".trivyignore") for v in found)


def test_scanner_wrapper_and_stray_vex_documents_are_refused(repo):
    _mutate(repo, 'exec trivy "$@"', 'exec trivy "$@" --vex "$NIJA_VEX"', rel="scripts/run_trivy_scan.sh")
    (repo / "draft.openvex.json").write_text("{}")
    found = guard.violations(repo)
    assert any("scanner wrapper mentions VEX" in v for v in found)
    assert any(v.startswith("draft.openvex.json") for v in found)


def test_logical_commands_join_continuations_and_quotes():
    script = "# c\nfoo \\\n  --vex x \\\n  y\njq -e 'a and\n  b' f >/dev/null\n"
    assert guard.logical_commands(script) == ["foo --vex x y", "jq -e 'a and b' f >/dev/null"]


def test_normalized_shell_resolves_literal_words_without_evaluating_commands():
    shell = 'part="cer"; report --cert="re""port" "${part}tify" "$(compute)"'
    assert guard.normalized_shell(shell) == "; report --cert=report certify $(compute)"


def test_cli_exit_codes(repo, capsys):
    assert guard.main(["--root", str(ROOT)]) == 0
    _mutate(repo, "          cache-db: false\n", "          cache-db: false\n          vex: d\n")
    assert guard.main(["--root", str(repo)]) == 1


def test_guard_and_test_file_names_are_not_vex_consumption_but_flags_still_are(repo):
    wf = repo / ".github/workflows/certify.yml"
    wf.write_text("on:\n  pull_request:\n    paths: ['tests/test_vex_scanner_isolation.py']\njobs:\n  t:\n"
                  "    runs-on: x\n    steps:\n      - run: python -m pytest tests/test_vex_scanner_isolation.py\n"
                  "      - run: python scripts/check_vex_scanner_isolation.py\n")
    assert guard.violations(repo) == []
    wf.write_text(wf.read_text() + "      - run: grype x --vex tests/test_vex_scanner_isolation.py\n")
    assert any("certify.yml" in v and "VEX referenced outside" in v for v in guard.violations(repo))


def test_pins_file_must_hold_exactly_the_five_reviewed_steps(repo):
    pins = repo / "docs/security/vex/pinned-candidate-workflow-steps.json"
    pins.unlink()
    found = guard.violations(repo)
    assert any("pinned-candidate-workflow-steps.json" in v for v in found)
    assert any("evidence step changed" in v for v in found)


@pytest.mark.parametrize("setting", ["true", "${{ matrix.allow_failure }}"])
def test_candidate_scanner_job_must_propagate_failure(repo, setting):
    found = _mutate(repo, "    runs-on: ubuntu-24.04\n",
                    f"    runs-on: ubuntu-24.04\n    continue-on-error: {setting}\n")
    assert any("scanner job must propagate failures" in v for v in found), found


def test_artifact_scanner_step_must_propagate_failure(repo):
    found = _mutate(repo, "      id: grype-scan\n",
                    "      id: grype-scan\n      continue-on-error: true\n",
                    rel=".github/workflows/artifact-scanning.yml")
    assert any("scanner step must propagate failures" in v for v in found), found


def test_explicit_false_preserves_scanner_job_failure_propagation(repo):
    found = _mutate(repo, "    runs-on: ubuntu-24.04\n",
                    "    runs-on: ubuntu-24.04\n    continue-on-error: false\n")
    assert found == []
