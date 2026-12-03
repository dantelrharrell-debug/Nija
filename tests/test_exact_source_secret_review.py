"""Keep exact false-positive reviews from concealing changed credentials."""
from contextlib import redirect_stdout, redirect_stderr
import copy
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys

from detect_secrets.pre_commit_hook import main as hook_main
import pytest
import yaml

from scripts.check_reviewed_secret_context import (
    CURRENT_REVIEW_FILES, CURRENT_REVIEW_MANIFEST, FULL_SCAN_REVIEW_FILES,
    MANIFEST, METADATA_REFRESH_REVIEW_FILES, RECOVERY_REVIEW_SOURCES,
    TIQ72_MANIFEST, check_context, check_all_context,
    normalize_current_review_for_historical_comparison,
)

ROOT = Path(__file__).resolve().parents[1]


def historical_baseline_before_documentation_removal(current: dict, root: Path) -> dict:
    """Normalize one source-proven later deletion in a comparison copy only."""
    name = "GETTING_STARTED.md"
    source = root / name
    assert source.resolve() == source.absolute() and source.is_file()
    expected_source = (
        "20:28:af:e0:25:13:55:53:88:79:79:e6:e1:bf:cd:f1:"
        "6d:2a:9d:0d:9f:0c:0a:6b:c7:d4:09:14:d5:21:b6:33"
    ).replace(":", "")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == expected_source
    # The current source has no candidate at this path. The same marker hash
    # can legitimately remain at other reviewed paths and must not be removed.
    assert name not in current["results"]
    comparison = copy.deepcopy(current)
    comparison["results"][name] = [{
        "type": "Private Key",
        "filename": name,
        "hashed_secret": (
            "f0:77:8f:3e:14:0a:61:d5:bb:be:d5:43:07:73:e5:2a:f2:f5:fb:a4"
        ).replace(":", ""),
        "is_verified": False,
        "line_number": 62,
    }]
    return comparison


def test_documentation_removal_normalization_does_not_mutate_or_hide_other_changes(tmp_path):
    """Only the exact removed path is restored for the older review comparison."""
    (tmp_path / "GETTING_STARTED.md").write_bytes((ROOT / "GETTING_STARTED.md").read_bytes())
    current = json.loads((ROOT / ".secrets.baseline").read_text())
    original = copy.deepcopy(current)
    comparison = historical_baseline_before_documentation_removal(current, tmp_path)
    assert current == original
    restored = comparison["results"].pop("GETTING_STARTED.md")
    assert comparison == original
    # Other paths retaining the same detector identity stay exactly unchanged.
    identity = restored[0]["hashed_secret"]
    assert any(row["hashed_secret"] == identity
               for rows in original["results"].values() for row in rows)
    unrelated = next(iter(current["results"]))
    del current["results"][unrelated]
    current["results"]["unreviewed.py"] = [{"type": "Secret Keyword", "line_number": 1}]
    changed = historical_baseline_before_documentation_removal(current, tmp_path)
    assert unrelated not in changed["results"]
    assert changed["results"]["unreviewed.py"] == current["results"]["unreviewed.py"]
    assert changed != historical_baseline_before_documentation_removal(original, tmp_path)


@pytest.mark.parametrize("change", ["source", "path_entry", "symlink"])
def test_documentation_removal_normalization_rejects_unreviewed_context(tmp_path, change):
    """Source drift and any restored candidate at the removed path still deny."""
    source = tmp_path / "GETTING_STARTED.md"
    source.write_bytes((ROOT / "GETTING_STARTED.md").read_bytes())
    current = json.loads((ROOT / ".secrets.baseline").read_text())
    if change == "source":
        source.write_bytes(source.read_bytes() + b"unreviewed source change\n")
    elif change == "path_entry":
        current["results"][source.name] = [{"type": "Private Key", "line_number": 62}]
    else:
        source.unlink()
        source.symlink_to(ROOT / source.name)
    with pytest.raises(AssertionError):
        historical_baseline_before_documentation_removal(current, tmp_path)


def normalize_reviewed_recovery_pin_replacements(current):
    """Check three public file digests before comparing the historical baseline."""
    name = "ops/recovery/render_readonly_baseline.json"
    pins = json.loads((ROOT / name).read_text())["source_sha256"]
    replacements = (
        ("bot/kraken_live_history_recovery.py", 10,
         "bf:d7:45:d6:8e:48:69:7f:37:d8:7a:82:8f:f9:5f:9a:d0:0f:81:b6"),
        ("bot/broker_manager.py", 15,
         "93:50:a9:d3:ef:51:4c:73:6b:e6:88:06:15:5d:ed:b8:82:1a:44:5a"),
        ("start.sh", 19,
         "32:a7:f6:5b:69:fe:c0:d3:0a:48:45:46:1d:ce:4f:31:ea:90:24:b4"),
    )
    digests = {source: hashlib.sha256((ROOT / source).read_bytes()).hexdigest()
               for source, _, _ in replacements}
    mismatches = [source for source, digest in digests.items() if pins.get(source) != digest]
    if mismatches:
        pytest.fail("recovery_source_pin_mismatch: " + ", ".join(mismatches), pytrace=False)
    for source, line, original in replacements:
        digest = digests[source]
        identity = hashlib.sha1(digest.encode(), usedforsecurity=False).hexdigest()
        matches = [row for row in current["results"][name]
                   if row["type"] == "Hex High Entropy String"
                   and row["line_number"] == line and row["hashed_secret"] == identity]
        assert len(matches) == 1
        assert not any(row["hashed_secret"] == original.replace(":", "")
                       for row in current["results"][name])
        matches[0]["hashed_secret"] = original.replace(":", "")


@pytest.mark.parametrize("source", [
    "bot/kraken_live_history_recovery.py", "bot/broker_manager.py", "start.sh",
])
def test_public_recovery_digest_review_rejects_substitution(tmp_path, monkeypatch, source):
    """An exact public digest review must never allow a replacement candidate."""
    name = "ops/recovery/render_readonly_baseline.json"
    target = tmp_path / name
    target.parent.mkdir(parents=True)
    target.write_bytes((ROOT / name).read_bytes())
    baseline_path = tmp_path / ".secrets.baseline"
    baseline = json.loads((ROOT / ".secrets.baseline").read_text())
    baseline["results"] = {name: baseline["results"][name]}
    baseline_path.write_text(json.dumps(baseline))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", name], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert hook_main(["--json", "--baseline", str(baseline_path), name]) == 0
    payload = json.loads(target.read_text())
    payload["source_sha256"][source] = hashlib.sha256(b"unreviewed-public-digest-substitution").hexdigest()
    target.write_text(json.dumps(payload, indent=2) + "\n")
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert hook_main(["--json", "--baseline", str(baseline_path), name]) == 1


def _reviewed_source_drift(root: Path, review: dict) -> list[str]:
    """Identify reviewed source drift by path only; never export source or digests."""
    changed = []
    for name, expected in review["files"].items():
        if not isinstance(name, str):
            changed.append("invalid_review_path")
            continue
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or str(path) != name:
            changed.append("invalid_review_path")
            continue
        source = root / name
        try:
            if (source.resolve() != source.absolute() or not source.is_file()
                    or hashlib.sha256(source.read_bytes()).hexdigest()
                    != expected.replace(":", "")):
                changed.append(name)
        except (OSError, ValueError, TypeError):
            changed.append(name)
    return changed


def _reviewed_source_checkout_reason(root: Path, review: dict, name: str) -> str:
    """Classify a failed source pin using only local Git evidence, never bytes."""
    try:
        name_path = PurePosixPath(name)
        if name_path.is_absolute() or ".." in name_path.parts or str(name_path) != name:
            return "reviewed_path_invalid"
        expected = review["files"][name].replace(":", "")
        original = subprocess.run(
            ["git", "show", "HEAD:" + name], cwd=root, capture_output=True, check=True,
        ).stdout
        if hashlib.sha256(original).hexdigest() != expected:
            return "committed_source_review_pin_mismatch"
        target = root / name
        if target.resolve() != target.absolute() or not target.is_file():
            return "worktree_source_path_invalid"
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            return "worktree_source_changed_from_commit"
        return "source_matches_reviewed_commit"
    except (OSError, KeyError, ValueError, TypeError, subprocess.CalledProcessError):
        return "committed_source_unavailable"


def _reviewed_source_drift_summary(root: Path, review: dict) -> str:
    """Provide paths and fixed reason codes only; source and hashes remain private."""
    paths = _reviewed_source_drift(root, review)
    if not paths:
        return "manifest_validation_failed"
    return ", ".join(
        path + "=" + _reviewed_source_checkout_reason(root, review, path)
        for path in paths
    )


def normalize_additional_tiq72_review_for_historical_comparison(current):
    """Remove only separately source-pinned 2026-11-18 identities in a copy.

    The original 142-candidate regression below remains exact. A new review
    cannot silently alter or expand the historical baseline comparison.
    """
    assert check_all_context(ROOT)
    review = json.loads((ROOT / TIQ72_MANIFEST).read_text())
    assert current.pop("reviewed_additional_context_manifest") == TIQ72_MANIFEST
    assert len(review["entries"]) == 6
    assert len(review["files"]) == 6
    stale = review["replaced_stale_identity"]
    for item in review["entries"]:
        path, line, kind, hashed = (
            item["path"], item["line"], item["type"], item["detector_sha1"]
        )
        rows = current["results"][path]
        candidates = [
            row for row in rows
            if (row["line_number"], row["type"], row["hashed_secret"])
            == (line, kind, hashed.replace(":", ""))
        ]
        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate["is_secret"] is False and candidate["is_verified"] is False
        if (path, line, kind) == (
            stale["path"], stale["line"], stale["type"]
        ):
            assert hashed == stale["current_detector_sha1"]
            candidate["hashed_secret"] = stale["previous_detector_sha1"].replace(":", "")
        else:
            rows.remove(candidate)
            if not rows:
                del current["results"][path]


def test_supplemental_tiq72_review_is_source_bound_and_exact():
    for manifest, reason in ((MANIFEST, "historical_review_source_mismatch"),
                             (TIQ72_MANIFEST, "supplemental_review_source_mismatch")):
        if not check_context(ROOT, manifest):
            review = json.loads((ROOT / manifest).read_text())
            pytest.fail(reason + ": " + _reviewed_source_drift_summary(ROOT, review),
                        pytrace=False)
    assert check_all_context(ROOT), "reviewed_candidate_mapping_mismatch"
    baseline = normalize_current_review_for_historical_comparison(
        ROOT, json.loads((ROOT / ".secrets.baseline").read_text()),
    )
    review = json.loads((ROOT / TIQ72_MANIFEST).read_text())
    assert baseline["reviewed_additional_context_manifest"] == TIQ72_MANIFEST
    assert len(review["entries"]) == 6
    assert len(review["files"]) == 6
    assert check_context(ROOT, TIQ72_MANIFEST)
    observed = {
        (e["path"], e["line"], e["type"], e["detector_sha1"])
        for e in review["entries"]
    }
    assert len(observed) == 6
    assert {e["category"] for e in review["entries"]} == {
        "provider_public_price_id", "language_type_check", "source_sha256_digest"
    }
    for path, line, kind, hashed in observed:
        matches = [
            x for x in baseline["results"][path]
            if (x["line_number"], x["type"], x["hashed_secret"])
            == (line, kind, hashed.replace(":", ""))
        ]
        assert len(matches) == 1
        assert matches[0]["is_secret"] is False
        assert matches[0]["is_verified"] is False


def test_supplemental_source_drift_fails_closed(tmp_path):
    """Changed reviewed source must not inherit its old detector exception."""
    # The checkout checks above enforce the actual approved review. Use an
    # internally consistent fixture here so existing drift cannot mask this denial.
    target, _ = fixture_review(tmp_path, manifest_path=TIQ72_MANIFEST)
    assert check_context(tmp_path, TIQ72_MANIFEST)
    target.write_bytes(target.read_bytes() + b"\n// unreviewed code change\n")
    assert not check_context(tmp_path, TIQ72_MANIFEST)


def test_review_adds_only_the_exact_142_reviewed_identities():
    before = json.loads(subprocess.check_output([
        "git", "show", "15b64ddcb44fa67f33a336b799ee8f89b1bc1fe9:.secrets.baseline",
    ], cwd=ROOT))
    current = historical_baseline_before_documentation_removal(
        json.loads((ROOT / ".secrets.baseline").read_text()), ROOT,
    )
    current = normalize_current_review_for_historical_comparison(ROOT, current)
    normalize_reviewed_recovery_pin_replacements(current)
    normalize_additional_tiq72_review_for_historical_comparison(current)
    # Normalize only the separately reviewed public source-digest replacement
    # before checking the original 142-candidate review. All other identities,
    # audit flags, metadata and detector configuration remain checked below.
    consumer = "bot/kraken_identity_request_recovery_v491.py"
    digest = (
        "69:e4:61:77:11:01:3c:ad:18:54:6e:db:9e:e2:18:32:"
        "44:1d:88:b6:b8:4e:26:a1:76:bd:7c:ff:6b:c2:48:ce"
    ).replace(":", "")
    assert hashlib.sha256((ROOT / consumer).read_bytes()).hexdigest() == digest
    replacement = hashlib.sha1(digest.encode(), usedforsecurity=False).hexdigest()
    assert replacement == "cf:fe:4e:38:59:17:70:46:6a:fb:d7:96:43:f0:a9:b7:3f:0d:e0:28".replace(":", "")
    original = "13:d4:20:a6:f4:c6:49:56:89:a8:95:5d:10:6a:01:4a:c6:0e:2d:30".replace(":", "")
    for name in ("ops/recovery/render_readonly_baseline.json",
                 "scripts/nija_kraken_instance_diagnostic.py"):
        rows = current["results"][name]
        matches = [row for row in rows if row["type"] == "Hex High Entropy String"
                   and row["hashed_secret"] == replacement]
        assert len(matches) == 1
        assert not any(row["hashed_secret"] == original for row in rows)
        matches[0]["hashed_secret"] = original
    review = json.loads((ROOT / MANIFEST).read_text())
    assert current["reviewed_context_manifest"] == MANIFEST
    assert {k: v for k, v in before.items() if k != "results"} == {
        k: v for k, v in current.items() if k not in {"results", "reviewed_context_manifest"}
    }
    assert len(review["entries"]) == 142
    assert len(review["files"]) == 78
    assert check_context(ROOT), (
        "Reviewed context invalid (paths only): "
        + _reviewed_source_drift_summary(ROOT, review)
    )
    old = {(p, x["type"], x["hashed_secret"]): x
           for p, rows in before["results"].items() for x in rows}
    new = {(p, x["type"], x["hashed_secret"]): x
           for p, rows in current["results"].items() for x in rows}
    for key in old.keys() & new.keys():
        assert {k: v for k, v in old[key].items() if k not in {"line_number", "filename"}} == {
            k: v for k, v in new[key].items() if k not in {"line_number", "filename"}
        }
    assert {(k[0], k[1], old[k]["line_number"]) for k in old.keys() - new.keys()} == {
        (x["path"], x["type"], x["old_line"])
        for x in review["baseline_refresh"]["removed_absent_identities"]
    }
    assert len(old.keys() - new.keys()) == 10
    assert {(k[0], k[1], old[k]["line_number"], new[k]["line_number"])
            for k in old.keys() & new.keys() if old[k] != new[k]} == {
        (x["path"], x["type"], x["old_line"], x["new_line"])
        for x in review["baseline_refresh"]["normalized_existing_metadata"]
    }
    additions = [value for key, value in new.items() if key not in old]
    assert len(additions) == 142
    assert {(x["filename"], x["line_number"], x["type"]) for x in additions} == {
        (x["path"], x["line"], x["type"]) for x in review["entries"]
    }
    assert all(x["is_secret"] is False and x["is_verified"] is False for x in additions)


@pytest.fixture
def current_review_fixture(tmp_path):
    """Copy only public files needed to exercise the immutable current review."""
    for name in {*CURRENT_REVIEW_FILES, *RECOVERY_REVIEW_SOURCES, CURRENT_REVIEW_MANIFEST}:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    baseline = json.loads((ROOT / ".secrets.baseline").read_text())
    review = json.loads((tmp_path / CURRENT_REVIEW_MANIFEST).read_text())
    return tmp_path, baseline, review


def current_review_row(baseline, item):
    return next(row for row in baseline["results"][item["path"]]
                if (row["type"], row["hashed_secret"])
                == (item["type"], item["detector_sha1"].replace(":", "")))


def test_current_review_normalizes_only_its_delta_without_mutating_input(current_review_fixture):
    root, baseline, review = current_review_fixture
    original = copy.deepcopy(baseline)
    comparison = normalize_current_review_for_historical_comparison(root, baseline)
    assert baseline == original
    assert "reviewed_current_context_manifest" not in comparison
    for item in review["additions"] + review["full_scan_additions"]:
        assert not any(row["hashed_secret"] == item["detector_sha1"].replace(":", "")
                       for row in comparison["results"].get(item["path"], []))
    for item in review["removals"]:
        restored = current_review_row(comparison, item)
        assert restored["line_number"] == item["line"]
        assert restored["is_secret"] is False and restored["is_verified"] is False
    # An unrelated addition or deletion remains visible to the older exact
    # comparison; the current review must not silently normalize it away.
    unrelated = "unreviewed-current-review-probe.py"
    baseline["results"][unrelated] = [{"type": "Secret Keyword", "line_number": 1}]
    existing = next(path for path in baseline["results"] if path not in CURRENT_REVIEW_FILES)
    del baseline["results"][existing]
    changed = normalize_current_review_for_historical_comparison(root, baseline)
    assert changed["results"][unrelated] == baseline["results"][unrelated]
    assert existing not in changed["results"]
    assert changed != comparison


def test_full_scan_review_is_a_separate_fixed_delta(current_review_fixture):
    root, baseline, review = current_review_fixture
    assert len(review["additions"]) == 8
    additions = review["full_scan_additions"]
    assert len(additions) == 36
    assert {item["path"] for item in additions} == FULL_SCAN_REVIEW_FILES
    assert len(FULL_SCAN_REVIEW_FILES) == 10 and len(CURRENT_REVIEW_FILES) == 34
    evidence = review["full_scan_followup"]
    assert evidence["tracked_file_count"] == 4340
    assert evidence["absent_tracked_file_count"] == 0
    assert evidence["reviewed_source_context_valid"] is True
    assert evidence["baseline_would_change"] is False
    assert evidence["prior_baseline_location_count"] == 461
    assert evidence["scanner_baseline_location_count"] == 461
    assert evidence["scanner_exit_code"] == 1
    assert evidence["outcome"] == "unbaselined_candidates"
    assert evidence["inventory_index_tree"] != evidence["reviewed_source_index_tree"]
    assert sum(len(rows) for rows in baseline["results"].values()) == 493
    comparison = normalize_current_review_for_historical_comparison(root, baseline)
    for item in additions:
        row = current_review_row(baseline, item)
        assert row["is_secret"] is False and row["is_verified"] is False
        assert not any(row["hashed_secret"] == item["detector_sha1"].replace(":", "")
                       for row in comparison["results"].get(item["path"], []))


@pytest.mark.parametrize("change", [
    "missing", "identity", "duplicate", "line", "bool_line", "flags", "integer_flag", "path",
])
def test_full_scan_review_rejects_baseline_tampering(current_review_fixture, change):
    root, baseline, review = current_review_fixture
    item = review["full_scan_additions"][0]
    row = current_review_row(baseline, item)
    if change == "missing":
        baseline["results"][item["path"]].remove(row)
    elif change == "identity":
        row["hashed_secret"] = hashlib.sha1(b"unreviewed full-scan identity", usedforsecurity=False).hexdigest()
    elif change == "duplicate":
        baseline["results"][item["path"]].append(copy.deepcopy(row))
    elif change == "line":
        row["line_number"] += 1
    elif change == "bool_line":
        row["line_number"] = True
    elif change == "flags":
        row["is_verified"] = True
    elif change == "integer_flag":
        row["is_secret"] = 0
    else:
        row["filename"] = "unreviewed-full-scan-path.py"
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


@pytest.mark.parametrize("source_path", sorted(FULL_SCAN_REVIEW_FILES))
def test_full_scan_review_rejects_each_complete_source_drift(current_review_fixture, source_path):
    root, baseline, _ = current_review_fixture
    source = root / source_path
    source.write_bytes(source.read_bytes() + b"\nunreviewed full-file change\n")
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


def test_ci_merge_coordinate_refresh_is_exact(current_review_fixture):
    root, baseline, review = current_review_fixture
    name = "tests/test_nija_offhost_backup_verify_deployment_pin.py"
    rows = review["ci_merge_coordinate_corrections"]
    assert len(rows) == 2 and {item["path"] for item in rows} == {name}
    assert [(item["historical_line"], item["previous_baseline_line"], item["current_line"])
            for item in rows] == [(43, 43, 42), (44, 44, 43)]
    evidence = review["ci_merge_followup"]
    assert evidence["scanner_exit_code"] == 3
    assert evidence["unbaselined_candidate_count"] == 0
    assert evidence["temporary_baseline_diff_read"] is False
    assert hashlib.sha256((root / name).read_bytes()).hexdigest() == (
        evidence["current_source_sha256"].replace(":", "")
    )
    assert sum(len(items) for items in baseline["results"].values()) == 493
    comparison = normalize_current_review_for_historical_comparison(root, baseline)
    for item in rows:
        assert current_review_row(baseline, item)["line_number"] == item["current_line"]
        assert current_review_row(comparison, item)["line_number"] == item["historical_line"]


@pytest.mark.parametrize("row_index", [0, 1])
def test_ci_merge_coordinate_refresh_rejects_stale_lines(current_review_fixture, row_index):
    root, baseline, review = current_review_fixture
    item = review["ci_merge_coordinate_corrections"][row_index]
    current_review_row(baseline, item)["line_number"] = item["previous_baseline_line"]
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


def test_ci_merge_coordinate_refresh_rejects_source_drift(current_review_fixture):
    root, baseline, review = current_review_fixture
    source = root / review["ci_merge_coordinate_corrections"][0]["path"]
    source.write_bytes(source.read_bytes() + b"\nunreviewed source change\n")
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


def test_current_review_documents_sandbox_coordinate_correction(current_review_fixture):
    root, baseline, review = current_review_fixture
    item = next(row for row in review["line_moves"]
                if row["path"] == "tests/test_course_sandbox_isolation.py")
    # Historical source/review line160, prior stale baseline161, current214.
    assert (item["historical_line"], item["previous_baseline_line"], item["current_line"]) == (160, 161, 214)
    comparison = normalize_current_review_for_historical_comparison(root, baseline)
    assert current_review_row(baseline, item)["line_number"] == 214
    assert current_review_row(comparison, item)["line_number"] == 160


def test_current_review_pins_exact_course_digest_coordinate_corrections(current_review_fixture):
    root, baseline, review = current_review_fixture
    items = review["historical_coordinate_corrections"]
    assert len(items) == 8 and {item["path"] for item in items} == {"course_portal.py"}
    assert [item["previous_baseline_line"] for item in items] == list(range(35, 43))
    assert [item["historical_line"] for item in items] == list(range(32, 40))
    assert [item["current_line"] for item in items] == list(range(38, 46))
    comparison = normalize_current_review_for_historical_comparison(root, baseline)
    for item in items:
        current = current_review_row(baseline, item)
        historical = current_review_row(comparison, item)
        assert current["line_number"] == item["current_line"]
        assert historical == {**current, "line_number": item["historical_line"]}


@pytest.mark.parametrize("missing", ["current", "additional", "both"])
def test_active_contract_requires_both_supplemental_review_bindings(monkeypatch, missing):
    assert check_all_context(ROOT)
    baseline = json.loads((ROOT / ".secrets.baseline").read_text())
    if missing in {"current", "both"}:
        baseline.pop("reviewed_current_context_manifest")
    if missing in {"additional", "both"}:
        baseline.pop("reviewed_additional_context_manifest")
    original_read = Path.read_text

    def altered_baseline(path, *args, **kwargs):
        if path == ROOT / ".secrets.baseline":
            return json.dumps(baseline)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", altered_baseline)
    assert not check_all_context(ROOT)


@pytest.mark.parametrize("change", [
    "missing_binding", "missing_primary_binding", "missing_supplemental_binding",
    "wrong_binding", "missing_addition", "substituted_identity",
    "duplicate_identity", "removed_identity_returned", "changed_line", "bool_line",
    "changed_audit_flag", "integer_audit_flag", "changed_recovery_identity",
])
def test_current_review_rejects_tampering_in_supplied_baseline(current_review_fixture, change):
    root, baseline, review = current_review_fixture
    item = review["additions"][0]
    row = current_review_row(baseline, item)
    if change == "missing_binding":
        baseline.pop("reviewed_current_context_manifest")
    elif change == "missing_primary_binding":
        baseline.pop("reviewed_context_manifest")
    elif change == "missing_supplemental_binding":
        baseline.pop("reviewed_additional_context_manifest")
    elif change == "wrong_binding":
        baseline["reviewed_current_context_manifest"] = MANIFEST
    elif change == "missing_addition":
        baseline["results"][item["path"]].remove(row)
    elif change == "substituted_identity":
        row["hashed_secret"] = hashlib.sha1(b"unreviewed identity", usedforsecurity=False).hexdigest()
    elif change == "duplicate_identity":
        baseline["results"][item["path"]].append(copy.deepcopy(row))
    elif change == "removed_identity_returned":
        removed = review["removals"][0]
        baseline["results"].setdefault(removed["path"], []).append({
            "type": removed["type"], "filename": removed["path"],
            "line_number": removed["line"] + 1,
            "hashed_secret": removed["detector_sha1"].replace(":", ""),
            **removed["audit_flags"],
        })
    elif change == "changed_line":
        row["line_number"] += 1
    elif change == "bool_line":
        row["line_number"] = True
    elif change == "changed_audit_flag":
        row["is_verified"] = True
    elif change == "integer_audit_flag":
        row["is_verified"] = 0
    else:
        current_review_row(baseline, review["recovery_digest_replacements"][0])["hashed_secret"] = "0" * 40
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


@pytest.mark.parametrize("change", ["changed_source", "missing_source", "symlink_source", "self_approval"])
def test_current_review_rejects_source_or_template_substitution(current_review_fixture, change):
    root, baseline, review = current_review_fixture
    source = root / review["additions"][0]["path"]
    if change == "changed_source":
        source.write_bytes(source.read_bytes() + b"\nunreviewed source\n")
    elif change == "missing_source":
        source.unlink()
    elif change == "symlink_source":
        copy_path = root / "identical-source-copy"
        copy_path.write_bytes(source.read_bytes())
        source.unlink()
        source.symlink_to(copy_path)
    else:
        source = root / "ops/recovery/render_readonly_baseline.json"
        template = json.loads(source.read_text())
        template["operator_approved"] = True
        source.write_text(json.dumps(template))
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


def test_editing_review_and_baseline_together_cannot_substitute_an_identity(current_review_fixture):
    root, baseline, review = current_review_fixture
    item = review["additions"][0]
    row = current_review_row(baseline, item)
    substitute = hashlib.sha1(b"different unreviewed identity", usedforsecurity=False).digest()
    row["hashed_secret"] = substitute.hex()
    item["detector_sha1"] = substitute.hex(":")
    (root / CURRENT_REVIEW_MANIFEST).write_text(json.dumps(review, indent=2) + "\n")
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


def fixture_review(root, contents="public format marker\n", *, manifest_path=MANIFEST):
    source = root / "probe.py"
    source.write_text(contents)
    manifest = root / manifest_path
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "files": {"probe.py": hashlib.sha256(source.read_bytes()).digest().hex(":")},
        "entries": [{"path": "probe.py", "line": 1, "type": "Private Key"}],
    }))
    return source, manifest


def test_reviewed_source_drift_reports_only_paths_and_preserves_denial(tmp_path):
    source, manifest = fixture_review(tmp_path)
    review = json.loads(manifest.read_text())
    assert _reviewed_source_drift(tmp_path, review) == []
    changed_bytes = "changed fixture bytes must not appear in diagnostics"
    source.write_text(changed_bytes)
    paths = _reviewed_source_drift(tmp_path, review)
    assert paths == ["probe.py"]
    assert changed_bytes not in repr(paths)
    assert not check_context(tmp_path)


def test_checkout_drift_diagnosis_distinguishes_mutated_source_from_stale_pin(tmp_path):
    source, manifest = fixture_review(tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Source review test",
         "-c", "user.email=fixture@example.invalid",
         "commit", "-qm", "Reviewed fixture source"],
        cwd=tmp_path, check=True,
    )
    review = json.loads(manifest.read_text())
    assert _reviewed_source_checkout_reason(tmp_path, review, "probe.py") == "source_matches_reviewed_commit"
    canary = "synthetic fixture bytes must never enter a source review report"
    source.write_text(canary)
    reason = _reviewed_source_drift_summary(tmp_path, review)
    assert reason == "probe.py=worktree_source_changed_from_commit"
    assert canary not in reason
    assert not check_context(tmp_path)
    source.write_text("public format marker\n")
    review["files"]["probe.py"] = "00:" * 31 + "00"
    reason = _reviewed_source_drift_summary(tmp_path, review)
    assert reason == "probe.py=committed_source_review_pin_mismatch"
    assert canary not in reason
    manifest.write_text(json.dumps(review))
    assert not check_context(tmp_path)


def test_exact_source_passes_but_any_payload_or_context_change_denies(tmp_path):
    source, _ = fixture_review(tmp_path)
    assert check_context(tmp_path)
    source.write_text(source.read_text() + "new payload\n")
    assert not check_context(tmp_path)


def test_real_scan_wrapper_rejects_changed_review_before_detection(tmp_path):
    # Exercise the real active contract, including all three review bindings.
    # A minimal historical-only fixture must no longer bypass current reviews.
    names = {".secrets.baseline", MANIFEST, TIQ72_MANIFEST, CURRENT_REVIEW_MANIFEST,
             *CURRENT_REVIEW_FILES, *RECOVERY_REVIEW_SOURCES}
    for manifest in (MANIFEST, TIQ72_MANIFEST):
        names.update(json.loads((ROOT / manifest).read_text())["files"])
    for name in names:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    source = tmp_path / "tests/test_course_complete_delivery.py"
    # Keep this wrapper fixture's scan focused on one unchanged detection.
    # All source-pin inputs are present, but unrelated repository baseline
    # housekeeping belongs to the separate full tracked-checkout scan.
    tracked = [".secrets.baseline", MANIFEST, TIQ72_MANIFEST, CURRENT_REVIEW_MANIFEST,
               str(source.relative_to(tmp_path))]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    def commit():
        subprocess.run(["git", "add", "--", *tracked], cwd=tmp_path, check=True)
        subprocess.run([
            "git", "-c", "user.name=Source review test", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "Isolated review fixture",
        ], cwd=tmp_path, check=True)

    commit()
    report = tmp_path / "report.json"
    env = {k: v for k, v in os.environ.items() if k not in {"GITHUB_SHA", "GITHUB_EVENT_NAME"}}
    env["NIJA_DEFER_RUNTIME_SITE_HOOKS"] = "1"
    def invoke():
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts/run_baseline_secret_scan.py"), "--report", str(report)],
            cwd=tmp_path, capture_output=True, text=True, env=env, timeout=30,
        )

    assert invoke().returncode == 0
    assert json.loads(report.read_text())["tracked_file_count"] == len(tracked)
    report.unlink()
    source.write_bytes(source.read_bytes() + b"\n# changed source must remain private\n")
    commit()  # A clean committed checkout must still fail its stale review.
    result = invoke()
    assert result.returncode == 2
    assert json.loads(report.read_text())["outcome"] == "reviewed_source_context_changed"
    assert "changed source must remain private" not in report.read_text() + result.stdout + result.stderr


def test_marker_identity_collision_does_not_authorize_changed_pem_payload(tmp_path, monkeypatch):
    begin = "-----BEGIN " + "PRIVATE KEY-----"
    end = "-----END " + "PRIVATE KEY-----"
    source, _ = fixture_review(tmp_path, 'pem = "' + begin + '\\nQUJDRA==\\n' + end + '"\n')
    baseline = json.loads((ROOT / ".secrets.baseline").read_text())
    baseline.pop("reviewed_context_manifest")
    baseline["results"] = {}
    path = tmp_path / ".secrets.baseline"
    path.write_text(json.dumps(baseline))
    monkeypatch.chdir(tmp_path)
    output = io.StringIO()
    with redirect_stdout(output), redirect_stderr(io.StringIO()):
        assert hook_main(["--json", "--baseline", str(path), str(source)]) == 1
    first = json.loads(output.getvalue())["results"]
    first_hashes = {x["hashed_secret"] for rows in first.values() for x in rows if x["type"] == "Private Key"}
    assert first_hashes
    source.write_text(source.read_text().replace("QUJDRA==", "TkVXUEFZTE9BRA=="))
    output = io.StringIO()
    with redirect_stdout(output), redirect_stderr(io.StringIO()):
        assert hook_main(["--json", "--baseline", str(path), str(source)]) == 1
    second = json.loads(output.getvalue())["results"]
    assert first_hashes == {x["hashed_secret"] for rows in second.values() for x in rows if x["type"] == "Private Key"}
    assert not check_context(tmp_path)


@pytest.mark.parametrize("change", ["missing", "duplicate", "bad_digest", "traversal", "symlink", "missing_file"])
def test_invalid_or_substituted_review_denies(tmp_path, change):
    source, manifest = fixture_review(tmp_path)
    data = json.loads(manifest.read_text())
    if change == "missing":
        manifest.unlink()
    elif change == "duplicate":
        manifest.write_text('{"schema_version":1,"schema_version":1}')
    elif change == "bad_digest":
        data["files"]["probe.py"] = "invalid"
        manifest.write_text(json.dumps(data))
    elif change == "traversal":
        data["files"] = {"../probe.py": "0" * 64}
        data["entries"][0]["path"] = "../probe.py"
        manifest.write_text(json.dumps(data))
    elif change == "symlink":
        target = tmp_path / "other.py"
        target.write_bytes(source.read_bytes())
        source.unlink()
        source.symlink_to(target)
    else:
        source.unlink()
    assert not check_context(tmp_path)


def test_mandatory_workflow_and_precommit_validate_context():
    workflow = yaml.safe_load((ROOT / ".github/workflows/security-scan.yml").read_text())
    run = next(s["run"] for s in workflow["jobs"]["secrets-scan"]["steps"]
               if s.get("name") == "Validate baseline reporting regressions")
    assert "tests/test_exact_source_secret_review.py" in run
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hook = next(h for repo in config["repos"] for h in repo["hooks"] if h["id"] == "reviewed-secret-context")
    assert hook["always_run"] is True and hook["pass_filenames"] is False
    assert hook["entry"] == "python3 -S scripts/check_reviewed_secret_context.py"


def test_observed_full_scan_metadata_delta_is_fixed_and_nonmutating(current_review_fixture):
    root, baseline, review = current_review_fixture
    removed = review["full_scan_metadata_removals"]
    moved = review["full_scan_metadata_moves"]
    assert len(removed) == 4 and len(moved) == 8
    assert {item["path"] for item in removed + moved} == METADATA_REFRESH_REVIEW_FILES
    assert len(METADATA_REFRESH_REVIEW_FILES) == 9 and len(CURRENT_REVIEW_FILES) == 34
    evidence = review["full_scan_metadata_followup"]
    assert evidence["scanner_exit_code"] == 3
    assert evidence["unbaselined_candidate_count"] == evidence["added_row_count"] == 0
    assert (evidence["before_row_count"], evidence["after_row_count"]) == (497, 493)
    assert (evidence["removed_row_count"], evidence["moved_row_count"]) == (4, 8)
    assert evidence["row_metadata_changed"] is False
    assert evidence["temporary_result_delta_read"] is True
    assert sum(len(rows) for rows in baseline["results"].values()) == 493
    original = copy.deepcopy(baseline)
    comparison = normalize_current_review_for_historical_comparison(root, baseline)
    assert baseline == original
    for item in removed:
        assert not any(row["hashed_secret"] == item["detector_sha1"].replace(":", "")
                       for row in baseline["results"].get(item["path"], []))
        restored = current_review_row(comparison, item)
        assert restored["line_number"] == item["line"]
        assert {key: value for key, value in restored.items()
                if key in {"is_verified", "is_secret"}} == item["audit_flags"]
    for item in moved:
        current = current_review_row(baseline, item)
        assert current["line_number"] == item["current_line"]
        assert current_review_row(comparison, item) == {**current, "line_number": item["historical_line"]}


def test_offhost_fixture_refresh_preserves_reviewed_identities(current_review_fixture):
    root, baseline, review = current_review_fixture
    path = "bot/tests/test_offhost_ledger_evidence_report_v448.py"
    additions = [item for item in review["full_scan_additions"] if item["path"] == path]
    moved = next(item for item in review["full_scan_metadata_moves"] if item["path"] == path)
    assert [item["line"] for item in additions] == [98, 99]
    assert (moved["previous_baseline_line"], moved["historical_line"], moved["current_line"]) == (73, 73, 100)
    for item in additions + [moved]:
        row = current_review_row(baseline, item)
        assert row["line_number"] == item.get("line", item.get("current_line"))
        assert row["is_secret"] is False and row["is_verified"] is False
    normalize_current_review_for_historical_comparison(root, baseline)


@pytest.mark.parametrize("row_index", range(4))
def test_full_scan_metadata_review_rejects_restored_obsolete_allowance(current_review_fixture, row_index):
    root, baseline, review = current_review_fixture
    item = review["full_scan_metadata_removals"][row_index]
    baseline["results"].setdefault(item["path"], []).append({
        "type": item["type"], "filename": item["path"],
        "hashed_secret": item["detector_sha1"].replace(":", ""),
        "line_number": item["line"], **item["audit_flags"],
    })
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


@pytest.mark.parametrize("row_index", range(8))
def test_full_scan_metadata_review_rejects_stale_coordinate(current_review_fixture, row_index):
    root, baseline, review = current_review_fixture
    item = review["full_scan_metadata_moves"][row_index]
    current_review_row(baseline, item)["line_number"] = item["previous_baseline_line"]
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)


@pytest.mark.parametrize("source_path", sorted(METADATA_REFRESH_REVIEW_FILES))
def test_full_scan_metadata_review_rejects_complete_source_drift(current_review_fixture, source_path):
    root, baseline, _ = current_review_fixture
    source = root / source_path
    source.write_bytes(source.read_bytes() + b"\n# unreviewed metadata source change\n")
    with pytest.raises(ValueError, match="current_source_review_invalid"):
        normalize_current_review_for_historical_comparison(root, baseline)
