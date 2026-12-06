"""Offline preflight for independently pinned Kraken startup candidate bytes.

Reads only the named files in an isolated staging directory. Never imports the
private resolver, registers a provider, talks to Kraken or authorizes orders.
Local claim verification is not a deployment approval or source-truth audit.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat

from bot.kraken_protected_startup_root import MANIFEST_NAME, SOURCE_NAME, _manifest
from bot.kraken_startup_receipts import approved_source_digest, verify_startup_receipt_set

_SERVICE = "srv-d98dsr5aeets73fpbaqg"


class Denied(ValueError):
    pass


def _read(root: Path, name: str, limit: int) -> bytes:
    target = (root / name).resolve(strict=True)
    if not target.is_relative_to(root):
        raise Denied("outside_staging_directory")
    fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_mode & 0o022
                or st.st_uid not in {0, os.geteuid()} or not 0 < st.st_size <= limit):
            raise Denied("unsafe_file_metadata")
        data = stream.read(limit + 1)
    if not data or len(data) != st.st_size or len(data) > limit:
        raise Denied("file_size_changed")
    return data


def inspect_candidate(stage: Path, binding_sha: str, source_sha: str,
                      release: str, image_sha: str) -> str:
    try:
        if not re.fullmatch("[0-9a-f]{40}", release) or any(
            not re.fullmatch("[0-9a-f]{64}", token)
            for token in (binding_sha, source_sha, image_sha)
        ):
            raise Denied("independent_pins_required")
        root = stage.resolve(strict=True)
        if root.is_relative_to(Path("/etc/secrets")):
            raise Denied("production_mount_not_allowed")
        if os.getenv("RENDER_SERVICE_ID") != _SERVICE or os.getenv("RENDER_GIT_COMMIT") != release:
            raise Denied("isolated_target_environment_mismatch")
        binding = _read(root, MANIFEST_NAME, 65536)
        if not hmac.compare_digest(hashlib.sha256(binding).hexdigest(), binding_sha):
            raise Denied("binding_differs_from_independent_pin")
        trust, receipts = _manifest(binding)
        if (trust.release_id != release or trust.image_sha256 != image_sha
                or trust.service_id != _SERVICE):
            raise Denied("target_pin_mismatch")
        if not verify_startup_receipt_set(receipts, trust):
            raise Denied("independent_receipts_denied")
        if not hmac.compare_digest(approved_source_digest(receipts), source_sha):
            raise Denied("source_pin_not_in_signed_receipt")
        source = _read(root, SOURCE_NAME, 131072)
        if not hmac.compare_digest(hashlib.sha256(source).hexdigest(), source_sha):
            raise Denied("source_differs_from_independent_pin")
        names = {n.name for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
        if not {"resolve_sources", "review_sources"}.issubset(names):
            raise Denied("reviewed_source_interface_missing")
        return "artifact_bytes_receipts_and_static_interfaces_verified"
    except Denied as e:
        return e.args[0]
    except SyntaxError:
        return "protected_source_syntax_denied"
    except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
        return "candidate_input_unavailable_or_invalid"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging-directory", type=Path, required=True)
    parser.add_argument("--binding-sha256", required=True)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--image-sha256", required=True, help="Bare lowercase hex digest")
    a = parser.parse_args()
    status = inspect_candidate(a.staging_directory, a.binding_sha256, a.source_sha256, a.release, a.image_sha256)
    print(json.dumps({"status": status, "source_executed": False, "authorizes_orders": False}))
    return 0 if status == "artifact_bytes_receipts_and_static_interfaces_verified" else 2


if __name__ == "__main__":
    raise SystemExit(main())
