"""Invalidate reviewed false positives whenever their complete source changes."""
from __future__ import annotations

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


SHA256_PATTERN = r"(?:[0-9a-f]{2}:){31}[0-9a-f]{2}"
SHA1_PATTERN = r"(?:[0-9a-f]{2}:){19}[0-9a-f]{2}"


def _refreshed_digest_matches(refreshed, name: str, pinned: str, actual: str) -> bool:
    """Accept new bytes only through an exact previous-to-current refresh record."""
    item = (refreshed or {}).get(name)
    return (isinstance(item, dict) and item.get("previous_sha256") == pinned
            and isinstance(item.get("current_sha256"), str)
            and re.fullmatch(SHA256_PATTERN, item["current_sha256"]) is not None
            and item["current_sha256"] != pinned
            and actual == item["current_sha256"].replace(":", ""))


def check_context(root: Path, manifest_path: str = MANIFEST, refreshed=None) -> bool:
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
                    or not re.fullmatch(SHA256_PATTERN, digest)):
                return False
            target = root / name
            if target.resolve() != target.absolute() or not target.is_file():
                return False
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
            if (actual != digest.replace(":", "")
                    and not _refreshed_digest_matches(refreshed, name, digest, actual)):
                return False
        if refreshed is not None and not set(refreshed) <= set(files):
            return False
        return True
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return False



# Supplemental exact-source review is intentionally separate from the historical
# 142-candidate ledger. No baseline-only exception is accepted without its
# complete source-byte pin, matching detector identity, and human review.
TIQ72_MANIFEST = "docs/security/tiq72-exact-source-secret-review-20261118.json"

# Dated refresh of both reviews. It never edits the historical manifests: each
# changed reviewed file is accepted only for its exact previous and current
# digests, and every added, moved or removed detector identity is listed.
REFRESH_MANIFEST = "docs/security/secret-baseline-refresh-20261205.json"
REFRESH_SCOPE = "exact_source_bound_baseline_refresh_20261205"


def _rows(baseline: dict, path: str, kind: str, hashed: str) -> list:
    return [row for row in baseline["results"].get(path, [])
            if row.get("type") == kind and row.get("hashed_secret") == hashed]


def _check_refresh(root: Path, baseline: dict):
    """Return (refreshes, removed identities) for a valid refresh, else None."""
    review = json.loads((root / REFRESH_MANIFEST).read_text(), object_pairs_hook=_unique)
    if review.get("schema_version") != 1 or review.get("scope") != REFRESH_SCOPE:
        return None
    if not check_context(root, REFRESH_MANIFEST):
        return None
    refreshes = review["refreshes"]
    if not isinstance(refreshes, dict) or not set(refreshes) <= {MANIFEST, TIQ72_MANIFEST}:
        return None
    for manifest_path, items in refreshes.items():
        pins = json.loads((root / manifest_path).read_text(), object_pairs_hook=_unique)["files"]
        if not isinstance(items, dict) or not items:
            return None
        for name, item in items.items():
            if name not in pins or item.get("previous_sha256") != pins[name]:
                return None
    identities = set()
    for item in review["entries"]:
        path, line, kind, hashed = item["path"], item["line"], item["type"], item["detector_sha1"]
        if (not isinstance(line, int) or line < 1 or not isinstance(hashed, str)
                or not re.fullmatch(SHA1_PATTERN, hashed) or (path, line, kind) in identities):
            return None
        identities.add((path, line, kind))
        matching = [row for row in _rows(baseline, path, kind, hashed.replace(":", ""))
                    if row.get("line_number") == line and row.get("is_secret") is False
                    and row.get("is_verified") is False]
        if len(matching) != 1:
            return None
    for item in review["moved_identities"]:
        rows = _rows(baseline, item["path"], item["type"], item["detector_sha1"].replace(":", ""))
        lines = [row.get("line_number") for row in rows]
        if (item["old_line"] == item["new_line"] or lines.count(item["new_line"]) != 1
                or item["old_line"] in lines):
            return None
    removed = set()
    for item in review["removed_identities"]:
        hashed = item["detector_sha1"]
        if not isinstance(hashed, str) or not re.fullmatch(SHA1_PATTERN, hashed):
            return None
        if _rows(baseline, item["path"], item["type"], hashed.replace(":", "")):
            return None
        removed.add((item["path"], item["line"], item["type"], hashed))
    return refreshes, removed


def check_all_context(root: Path) -> bool:
    """Validate each configured review and its exact baseline candidate bindings."""
    try:
        root = root.resolve()
        baseline = json.loads(
            (root / ".secrets.baseline").read_text(), object_pairs_hook=_unique
        )
        if baseline.get("reviewed_context_manifest") != MANIFEST:
            return False
        refreshes, removed = {}, set()
        refresh = baseline.get("reviewed_refresh_manifest")
        if refresh is not None:
            checked = _check_refresh(root, baseline) if refresh == REFRESH_MANIFEST else None
            if checked is None:
                return False
            refreshes, removed = checked
        if not check_context(root, MANIFEST, refreshes.get(MANIFEST)):
            return False
        additional = baseline.get("reviewed_additional_context_manifest")
        if additional is None:
            return TIQ72_MANIFEST not in refreshes
        if (additional != TIQ72_MANIFEST
                or not check_context(root, additional, refreshes.get(TIQ72_MANIFEST))):
            return False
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
                    not re.fullmatch(SHA1_PATTERN, hashed)):
                return False
            identity = (path, line, kind)
            if identity in identities:
                return False
            identities.add(identity)
            if (path, line, kind, hashed) in removed:
                continue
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
