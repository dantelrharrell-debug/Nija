"""Require both scanner reports and bind their evidence to the scanned image."""
import hashlib
import json
from pathlib import Path
import re
import sys

DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
COMMIT = re.compile(r"[a-f0-9]{40}")
REPORT_LIMIT = 16 * 1024 * 1024


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _load(path, tool):
    with Path(path).open("rb") as stream:
        raw = stream.read(REPORT_LIMIT + 1)
    if len(raw) > REPORT_LIMIT:
        raise ValueError("oversized report")
    document = json.loads(raw, object_pairs_hook=_unique)
    if document["version"] != "2.1.0" or len(document["runs"]) != 1:
        raise ValueError("unexpected SARIF schema")
    run = document["runs"][0]
    driver = run["tool"]["driver"]
    if driver["name"].lower() != tool or not driver.get("version"):
        raise ValueError("unexpected scanner")
    if not isinstance(run["results"], list):
        raise ValueError("invalid findings field")
    return run, hashlib.sha256(raw).hexdigest()


def verify(target_path, trivy_path, grype_path):
    target = _unique(line.split("=", 1) for line in Path(target_path).read_text().splitlines())
    image = target["local_image_id"]
    known = {image, target["build_config_digest"], target["build_manifest_digest"]}
    if not COMMIT.fullmatch(target["commit"]) or any(not DIGEST.fullmatch(value) for value in known):
        raise ValueError("invalid target identity")

    trivy, trivy_sha = _load(trivy_path, "trivy")
    grype, grype_sha = _load(grype_path, "grype")
    metadata = trivy["properties"]
    if metadata["imageName"] != image or metadata["imageID"] not in known:
        raise ValueError("Trivy result is not bound to target image")
    for finding in grype["results"]:
        refs = [
            location["fullyQualifiedName"]
            for group in finding["locations"]
            for location in group.get("logicalLocations", [])
        ]
        if not refs or not all(ref.startswith(image + "@") for ref in refs):
            raise ValueError("Grype finding is not bound to target image")

    return {
        "commit": target["commit"],
        "image_id": image,
        "trivy": {"sha256": trivy_sha, "findings": len(trivy["results"])},
        "grype": {
            "sha256": grype_sha,
            "findings": len(grype["results"]),
            "image_binding": "finding_locations" if grype["results"] else "workflow_target_only",
        },
    }


def main(args):
    try:
        if len(args) != 3 or not all(args):
            raise ValueError("both scanner reports are required")
        print(json.dumps(verify(*args), indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
        print("Container scanner reports are missing, invalid, or not bound to the target.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
