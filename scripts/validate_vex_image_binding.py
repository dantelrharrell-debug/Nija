#!/usr/bin/env python3
"""Fail-closed check that a CVE-2026-119586 VEX record matches one exact scanned image.

Reads the flattened image filesystem (``docker export`` tar on stdin or a
file), the VEX record and the sqlite-libs package verification JSON. The
binding is valid only when every check passes: the VEX product digest equals
the scanned image ID, the installed sqlite-libs version and architecture equal
the VEX subcomponent, the installed library bytes hash to the reviewed package
library, no ``sqlite3`` CLI entry exists and the library has no recover code
strings. Any mismatch, missing input or parse error makes the binding invalid
(exit 1). The result never applies or waives anything; it only records whether
an independently attested record could refer to this image.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

PRODUCT = re.compile(r"pkg:oci/[a-z0-9][a-z0-9._-]*@(sha256:[0-9a-f]{64})\?arch=amd64")
SUBCOMPONENT = re.compile(r"pkg:apk/alpine/sqlite-libs@([0-9][0-9A-Za-z.+_-]*)\?arch=(x86_64)")
RECOVER_MARKERS = (b"sqlite3_recover", b".recover", b"lost_and_found")


def _vex_binding(vex: dict) -> tuple[str, str, str]:
    if not isinstance(vex, dict):
        raise ValueError("invalid_vex_document")
    statements = vex.get("statements")
    if not isinstance(statements, list) or len(statements) != 1:
        raise ValueError("vex_must_have_one_statement")
    statement = statements[0]
    vulnerability = statement.get("vulnerability") if isinstance(statement, dict) else None
    if (not isinstance(vulnerability, dict) or vulnerability.get("name") != "CVE-2026-119586"
            or statement.get("status") != "not_affected"
            or statement.get("justification") != "vulnerable_code_not_present"):
        raise ValueError("unexpected_vex_statement")
    products = statement.get("products")
    if not isinstance(products, list) or len(products) != 1 or not isinstance(products[0], dict):
        raise ValueError("vex_must_have_one_product")
    match = PRODUCT.fullmatch(unquote(str(products[0].get("@id", ""))))
    subs = products[0].get("subcomponents")
    if not match or not isinstance(subs, list) or len(subs) != 1 or not isinstance(subs[0], dict):
        raise ValueError("vex_product_not_digest_bound")
    sub = SUBCOMPONENT.fullmatch(str(subs[0].get("@id", "")))
    if not sub:
        raise ValueError("vex_subcomponent_not_exact")
    return match[1], sub[1], sub[2]


def _installed_apk(db: str, name: str) -> tuple[str, str] | None:
    found = None
    for block in db.split("\n\n"):
        identity = {key: [] for key in "PVA"}
        for line in block.splitlines():
            if len(line) >= 2 and line[1] == ":" and line[0] in identity:
                identity[line[0]].append(line[2:])
        if name not in identity["P"]:
            continue
        if found is not None or any(len(values) != 1 or not values[0] for values in identity.values()):
            return None
        found = (identity["V"][0], identity["A"][0])
    return found


def inspect(stream, library_name: str) -> dict:
    """Collect the facts the binding needs from a flattened image tar stream."""
    facts = {"cli_entries": [], "apk_db": None, "library_sha256": None, "library_markers": None}
    targets = {"lib/apk/db/installed": 32 * 1024 * 1024,
               f"usr/lib/{library_name}": 16 * 1024 * 1024}
    seen = set()
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            path = str(PurePosixPath(member.name))
            name = PurePosixPath(path).name
            if name in {"sqlite3", "sqlite3.exe"} and not member.isdir():
                facts["cli_entries"].append(path)
            if path not in targets:
                continue
            if path in seen or not member.isfile() or not 0 < member.size < targets[path]:
                raise ValueError("ambiguous_rootfs_member")
            seen.add(path)
            data = archive.extractfile(member).read()
            if path == "lib/apk/db/installed":
                facts["apk_db"] = data.decode("utf-8")
            else:
                facts["library_sha256"] = hashlib.sha256(data).hexdigest()
                facts["library_markers"] = sorted(m.decode() for m in RECOVER_MARKERS if m in data)
    return facts


def validate(vex: dict, image_id: str, package: dict, facts: dict) -> dict:
    """Return the per-check result; ``binding_valid`` is true only if all pass."""
    digest, version, arch = _vex_binding(vex)
    libraries = package.get("library_sha256") or {}
    expected_library = next(iter(libraries.values()), None) if len(libraries) == 1 else None
    pkginfo = package.get("pkginfo")
    if not isinstance(pkginfo, dict):
        raise ValueError("invalid_package_metadata")
    installed = _installed_apk(facts.get("apk_db") or "", "sqlite-libs")
    checks = {
        "product_digest_matches_scanned_image": digest == image_id,
        "installed_sqlite_libs_matches_subcomponent": installed == (version, arch),
        "package_verification_matches_subcomponent": all(
            pkginfo.get(key) == [value]
            for key, value in (("pkgname", "sqlite-libs"), ("origin", "sqlite"), ("pkgver", version), ("arch", arch))
        ),
        "installed_library_matches_reviewed_package": bool(expected_library)
        and facts.get("library_sha256") == expected_library,
        "no_sqlite3_cli_entry": facts.get("cli_entries") == [],
        "no_recover_code_in_library": facts.get("library_markers") == [],
    }
    return {
        "image_id": image_id,
        "vex_product_digest": digest,
        "subcomponent": f"sqlite-libs@{version}?arch={arch}",
        "installed_sqlite_libs": list(installed) if installed else None,
        "installed_library_sha256": facts.get("library_sha256"),
        "checks": checks,
        "binding_valid": all(checks.values()),
        "applies_or_waives_anything": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vex", type=Path, required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--package-verification", type=Path, required=True)
    parser.add_argument("--rootfs-tar", type=Path, help="docker export tar; default stdin")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    result: dict
    try:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image_id):
            raise ValueError("invalid_image_id")
        vex = json.loads(args.vex.read_text(encoding="utf-8"))
        package = json.loads(args.package_verification.read_text(encoding="utf-8"))
        if not isinstance(package, dict):
            raise ValueError("invalid_package_document")
        libraries = package.get("library_sha256")
        if not isinstance(libraries, dict) or len(libraries) != 1:
            raise ValueError("package_must_name_one_library")
        library_path, checksum = next(iter(libraries.items()))
        if (not re.fullmatch(r"usr/lib/libsqlite3\.so\.[0-9]+(?:\.[0-9]+)+", library_path)
                or not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum)):
            raise ValueError("invalid_package_library_identity")
        library_name = PurePosixPath(library_path).name
        if args.rootfs_tar:
            with args.rootfs_tar.open("rb") as stream:
                facts = inspect(stream, library_name)
        else:
            facts = inspect(sys.stdin.buffer, library_name)
        result = validate(vex, args.image_id, package, facts)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, json.JSONDecodeError) as exc:
        result = {"image_id": args.image_id, "binding_valid": False, "error": type(exc).__name__,
                  "applies_or_waives_anything": False}
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"VEX image binding valid={str(result['binding_valid']).lower()} image={args.image_id}")
    return 0 if result["binding_valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
