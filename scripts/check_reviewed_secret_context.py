"""Invalidate reviewed false positives whenever their complete source changes."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re


MANIFEST = "docs/security/exact-source-secret-review-20261117.json"


def _unique(pairs):
    output = {}
    for key, value in pairs:
        if key in output:
            raise ValueError("duplicate_review_field")
        output[key] = value
    return output


def check_context(root: Path, manifest_path: str = MANIFEST) -> bool:
    """Require the exact reviewed files; disclose no source or candidate values."""
    try:
        root = root.resolve()
        manifest = json.loads((root / manifest_path).read_text(), object_pairs_hook=_unique)
        files, entries = manifest["files"], manifest["entries"]
        if (manifest["schema_version"] != 1 or not isinstance(files, dict)
                or not files or not isinstance(entries, list) or not entries):
            return False
        if {item["path"] for item in entries} != set(files):
            return False
        for name, digest in files.items():
            path = PurePosixPath(name)
            if (path.is_absolute() or ".." in path.parts or str(path) != name
                    or not isinstance(digest, str)
                    or not re.fullmatch(r"(?:[0-9a-f]{2}:){31}[0-9a-f]{2}", digest)):
                return False
            target = root / name
            if target.resolve() != target.absolute() or not target.is_file():
                return False
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest.replace(":", ""):
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return False



# Supplemental exact-source review is intentionally separate from the historical
# 142-candidate ledger. No baseline-only exception is accepted without its
# complete source-byte pin, matching detector identity, and human review.
TIQ72_MANIFEST = "docs/security/tiq72-exact-source-secret-review-20261118.json"
CURRENT_REVIEW_MANIFEST = "docs/security/exact-source-secret-refresh-20261201.json"
# This versioned review binds the exact identities, reasons and complete source
# pins. Editing a baseline AND its review metadata cannot invent another delta.
CURRENT_REVIEW_SHA256 = (
    "84:95:80:20:fb:1a:da:47:dd:26:60:e0:f7:4c:be:b6:"
    "70:52:c4:6d:04:11:92:cd:df:e4:d9:e3:b5:2b:75:3a"
)
FULL_SCAN_REVIEW_FILES = frozenset({
    "bot/kraken_identity_read_timing.py",
    "bot/tests/test_offhost_ledger_evidence_report_v448.py",
    "founding_trial_sandbox_receipt.py",
    "scripts/alpine_runtime_candidate_checks.py",
    "scripts/migrate_tiq72_upgrade6_isolated.py",
    "scripts/prepare_alpine_runtime_candidate.py",
    "scripts/sqlite_backport_candidate.py",
    "tests/test_render_runtime_build_sources.py",
    "tests/test_tiq72_real_postgres18_schema_ci.py",
    "web/trading-challenge/v515/server/tiq72-test-offer.mjs",
})
METADATA_REFRESH_REVIEW_FILES = frozenset({
    "api_server.py",
    "bot/broker_manager.py",
    "bot/tests/test_offhost_ledger_evidence_report_v448.py",
    "database/db_connection.py",
    "game_sandbox/test_v515.py",
    "render.yaml",
    "scripts/nija_apollo_readonly_probe.py",
    "scripts/nija_kraken_instance_diagnostic.py",
    "tests/test_kraken_instance_diagnostic.py",
})
CURRENT_REVIEW_FILES = frozenset({
    "course_portal.py",
    "ops/recovery/nija_current_instance_backup_capture_v4.sh",
    "ops/recovery/nija_offhost_backup_verify_v4.sh",
    "ops/recovery/render_readonly_baseline.json",
    "tests/test_course_complete_delivery.py",
    "tests/test_course_sandbox_isolation.py",
    "tests/test_nija_offhost_backup_verify_deployment_pin.py",
    "tests/test_profit_optimization_env_template_guard.py",
    "tests/test_render_lead_crm_sync.py",
    "tests/test_tiq72_commerce_integration.py",
    "web/trading-challenge/server/tiq72-isolated-v515-runtime.mjs",
    "web/trading-challenge/server/tiq72-stripe-test-readonly-preflight.mjs",
    "web/trading-challenge/server/tiq72-v515-auth-adapter.mjs",
    "web/trading-challenge/v515/approved-source-hashes.json",
    "web/trading-challenge/v515/server/v515-sandbox-http-adapter.mjs",
    "web/trading-challenge/v515/server/verified-report-service.mjs",
}) | FULL_SCAN_REVIEW_FILES | METADATA_REFRESH_REVIEW_FILES
RECOVERY_REVIEW_SOURCES = frozenset({
    "bot/kraken_live_history_recovery.py", "bot/broker_manager.py", "start.sh",
})


def _require_review(condition: bool) -> None:
    if not condition:
        raise ValueError("current_source_review_invalid")


def _review_digest(value: object, size: int) -> str:
    _require_review(isinstance(value, str) and re.fullmatch(
        rf"(?:[0-9a-f]{{2}}:){{{size - 1}}}[0-9a-f]{{2}}", value,
    ) is not None)
    return value.replace(":", "")


def _review_file(root: Path, name: str, digest: str) -> None:
    path = PurePosixPath(name)
    _require_review(not path.is_absolute() and ".." not in path.parts and str(path) == name)
    target = root / name
    _require_review(target.resolve() == target.absolute() and target.is_file())
    _require_review(hashlib.sha256(target.read_bytes()).hexdigest() == _review_digest(digest, 32))


def _review_rows(baseline: dict, item: dict) -> list[dict]:
    hashed = _review_digest(item["detector_sha1"], 20)
    return [row for row in baseline["results"].get(item["path"], [])
            if row.get("type") == item["type"] and row.get("hashed_secret") == hashed]


def _review_current_row(baseline: dict, item: dict, line: int, flags: dict) -> None:
    _require_review(type(line) is int and line > 0)
    _require_review(isinstance(flags, dict) and set(flags) <= {"is_secret", "is_verified"}
                    and flags.get("is_verified") is False
                    and all(value is False for value in flags.values()))
    rows = _review_rows(baseline, item)
    _require_review(len(rows) == 1)
    row = rows[0]
    observed_flags = {key: value for key, value in row.items()
                      if key in {"is_secret", "is_verified"}}
    _require_review(row.get("filename") == item["path"]
                    and type(row.get("line_number")) is int and row["line_number"] == line
                    and set(observed_flags) == set(flags)
                    and all(observed_flags[key] is value for key, value in flags.items()))


def _load_current_review(root: Path, baseline: dict) -> dict:
    """Validate this bounded review against the supplied current baseline."""
    _require_review(baseline.get("reviewed_context_manifest") == MANIFEST
                    and baseline.get("reviewed_additional_context_manifest") == TIQ72_MANIFEST
                    and baseline.get("reviewed_current_context_manifest") == CURRENT_REVIEW_MANIFEST)
    _review_file(root, CURRENT_REVIEW_MANIFEST, CURRENT_REVIEW_SHA256)
    review = json.loads((root / CURRENT_REVIEW_MANIFEST).read_text(), object_pairs_hook=_unique)
    _require_review(type(review["schema_version"]) is int and review["schema_version"] == 1
                    and review["scope"] == "exact_source_bound_review_refresh"
                    and review["historical_manifests"] == [MANIFEST, TIQ72_MANIFEST]
                    and set(review["files"]) == CURRENT_REVIEW_FILES)
    for name, digest in review["files"].items():
        _review_file(root, name, digest)
    seen = set()
    for group, count in (("additions", 8), ("full_scan_additions", 36),
                         ("full_scan_metadata_removals", 4), ("full_scan_metadata_moves", 8),
                         ("removals", 5), ("line_moves", 8),
                         ("historical_coordinate_corrections", 8),
                         ("ci_merge_coordinate_corrections", 2),
                         ("recovery_digest_replacements", 3)):
        entries = review[group]
        _require_review(isinstance(entries, list) and len(entries) == count)
        if group == "full_scan_additions":
            _require_review({item["path"] for item in entries} == FULL_SCAN_REVIEW_FILES)
        for item in entries:
            _require_review(item["path"] in CURRENT_REVIEW_FILES)
            identity = (item["path"], item["type"], _review_digest(item["detector_sha1"], 20))
            _require_review(identity not in seen)
            seen.add(identity)
            if group in {"removals", "full_scan_metadata_removals"}:
                _require_review(type(item["line"]) is int and item["line"] > 0
                                and not _review_rows(baseline, item))
            elif group in {"additions", "full_scan_additions"}:
                _review_current_row(baseline, item, item["line"],
                                    {"is_secret": False, "is_verified": False})
            elif group in {"line_moves", "historical_coordinate_corrections",
                           "ci_merge_coordinate_corrections", "full_scan_metadata_moves"}:
                _require_review(all(type(item[key]) is int and item[key] > 0
                                    for key in ("previous_baseline_line", "historical_line")))
                _review_current_row(baseline, item, item["current_line"], item["audit_flags"])
            else:
                _review_current_row(baseline, item, item["line"], item["audit_flags"])

    _require_review({item["path"] for item in review["full_scan_metadata_removals"]
                     + review["full_scan_metadata_moves"]} == METADATA_REFRESH_REVIEW_FILES)

    template_name = "ops/recovery/render_readonly_baseline.json"
    template = json.loads((root / template_name).read_text(), object_pairs_hook=_unique)
    _require_review(template["operator_approved"] is False
                    and all(template[key] is None for key in ("approval_reference", "deployment_id", "commit")))
    replacements = review["recovery_digest_replacements"]
    _require_review({item["source"] for item in replacements} == RECOVERY_REVIEW_SOURCES)
    for item in replacements:
        _require_review(item["path"] == template_name and item["type"] == "Hex High Entropy String")
        _review_file(root, item["source"], item["source_sha256"])
        current_digest = _review_digest(item["source_sha256"], 32)
        previous_digest = _review_digest(item["previous_source_sha256"], 32)
        _require_review(template["source_sha256"][item["source"]] == current_digest
                        and hashlib.sha1(current_digest.encode(), usedforsecurity=False).hexdigest()
                        == _review_digest(item["detector_sha1"], 20)
                        and hashlib.sha1(previous_digest.encode(), usedforsecurity=False).hexdigest()
                        == _review_digest(item["previous_detector_sha1"], 20))
        previous = {**item, "detector_sha1": item["previous_detector_sha1"]}
        _require_review(not _review_rows(baseline, previous))
    return review


def normalize_current_review_for_historical_comparison(root: Path, baseline: dict) -> dict:
    """Reverse only the validated review delta in a copy; preserve every other row.

    The committed baseline keeps current detections. Historical absent findings
    exist only in this comparison copy, never as scanner exceptions on disk.
    """
    review = _load_current_review(root.resolve(), baseline)
    comparison = copy.deepcopy(baseline)
    comparison.pop("reviewed_current_context_manifest")
    for item in review["additions"] + review["full_scan_additions"]:
        rows = comparison["results"][item["path"]]
        rows.remove(_review_rows(comparison, item)[0])
        if not rows:
            del comparison["results"][item["path"]]
    for item in review["removals"] + review["full_scan_metadata_removals"]:
        comparison["results"].setdefault(item["path"], []).append({
            "type": item["type"], "filename": item["path"],
            "hashed_secret": _review_digest(item["detector_sha1"], 20),
            "line_number": item["line"], **item["audit_flags"],
        })
    for item in (review["line_moves"] + review["historical_coordinate_corrections"]
                 + review["ci_merge_coordinate_corrections"] + review["full_scan_metadata_moves"]):
        _review_rows(comparison, item)[0]["line_number"] = item["historical_line"]
    return comparison


def check_all_context(root: Path) -> bool:
    """Validate each configured review and its exact baseline candidate bindings."""
    try:
        root = root.resolve()
        baseline = json.loads(
            (root / ".secrets.baseline").read_text(), object_pairs_hook=_unique
        )
        if baseline.get("reviewed_context_manifest") != MANIFEST:
            return False
        if not check_context(root):
            return False
        additional = baseline.get("reviewed_additional_context_manifest")
        if (additional != TIQ72_MANIFEST
                or baseline.get("reviewed_current_context_manifest") != CURRENT_REVIEW_MANIFEST
                or not check_context(root, additional)):
            return False
        baseline = normalize_current_review_for_historical_comparison(root, baseline)
        review = json.loads(
            (root / additional).read_text(), object_pairs_hook=_unique
        )
        entries = review["entries"]
        if (review.get("schema_version") != 1 or
                len(entries) != 6 or len(review["files"]) != 6):
            return False
        identities = set()
        for item in entries:
            path, line, kind, hashed = (
                item["path"], item["line"], item["type"], item["detector_sha1"]
            )
            if (not isinstance(line, int) or line < 1 or
                    not isinstance(hashed, str) or
                    not re.fullmatch(r"(?:[0-9a-f]{2}:){19}[0-9a-f]{2}", hashed)):
                return False
            identity = (path, line, kind)
            if identity in identities:
                return False
            identities.add(identity)
            matching = [
                row for row in baseline["results"].get(path, [])
                if (row.get("line_number"), row.get("type"),
                    row.get("hashed_secret")) == (line, kind, hashed.replace(":", ""))
                and row.get("is_secret") is False
                and row.get("is_verified") is False
            ]
            if len(matching) != 1:
                return False
        if {item["path"] for item in entries} != set(review["files"]):
            return False
        stale = review["replaced_stale_identity"]
        rows = baseline["results"].get(stale["path"], [])
        if any(
            row.get("line_number") == stale["line"]
            and row.get("type") == stale["type"]
            and row.get("hashed_secret") == stale["previous_detector_sha1"].replace(":", "")
            for row in rows
        ):
            return False
        return True
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return False

if __name__ == "__main__":
    valid = check_all_context(Path.cwd())
    print("Reviewed source context: " + ("unchanged" if valid else "changed or invalid; review required"))
    raise SystemExit(0 if valid else 2)
