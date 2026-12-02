#!/usr/bin/env python3
"""Prepare an experimental SQLite APK from original, hash-verified source.

This helper is used only by the isolated Alpine candidate. The CI signer proves
which build produced the package; it is not an Alpine signature, an independent
source review, an owner approval, or permission to deploy. Revision r100 is an
experiment identifier, not a supported production upgrade policy.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import http.client
import json
from pathlib import Path
import tarfile
import urllib.request
import zipfile


SQLITE_VERSION = "3.54.1"
APK_VERSION = SQLITE_VERSION + "-r100"
SOURCE_ID = "2026-10-16 14:45:20 555e07ef33f69a0957d24d8e555b702464a131d6f1607f4c3c1e4551e8e6ca76"
APORTS_COMMIT = "f8081b25590214e2695a4faa77c7892bd902a4e8"
PACKAGER = "NIJA isolated CI experiment; not an Alpine release or independent approval"
RECIPE_URL = (
    "https://raw.githubusercontent.com/alpinelinux/aports/"
    + APORTS_COMMIT + "/main/sqlite/APKBUILD"
)
RECIPE_SHA256 = "de648fc75c4ec249f958c9cf557793ab35a5a9e90b7d8758a3ec654f483117bd"
SOURCE_ARCHIVES = {
    "sqlite-autoconf-3540100.tar.gz": {
        "url": "https://www.sqlite.org/2026/sqlite-autoconf-3540100.tar.gz",
        "size": 3332984,
        "sha256": "926ef8d3eab93fbf6e06011901273eec076b25594a4e1cdadd50c987f4f6d64e",
        "sha3_256": "b6ced585c750916b1052667239a12c25a7ff34e7f06e1e6e01ecb0427657d9c4",
        "sha512": "3df4348f54f5cd0554eec6d91e1d08a70535b7b78f497b2c6f24910b5087f6ef70483c9e35fa388bd8f38483cb8d1cb84e98ccdd58b9f525a10e0cf48c8c6742",
    },
    "sqlite-src-3540100.zip": {
        "url": "https://www.sqlite.org/2026/sqlite-src-3540100.zip",
        "size": 14899528,
        "sha256": "387e7f6cad4797b17848c07d453dc6606917bb356a6cfe5a3abafd38c240c71b",
        "sha3_256": "877c6f4996ce7adb368686bce21638de9e3d91534832ad3d9d119037d1bc22ad",
        "sha512": "1c728b93da228d2c135096a5896728934d7d3eda4bdaa2dd05bb02812691ed56c8a4a9181b3b00215f5849d5cd8a191a7cbbc132f11b1fa2ebb6f8abaa92c677",
    },
}
UPSTREAM_TESTS = {
    "CVE-2026-119373": "ext/fts5/test/fts5prefix2.test",
    "CVE-2026-119374": "ext/fts5/test/fts5corruptB.test",
    "CVE-2026-119379": "ext/session/sessioncorrupt.test",
}
MAX_DOWNLOAD_BYTES = 16 * 1024 * 1024


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


class _ExactHTTP200(urllib.request.HTTPErrorProcessor):
    """Reject redirects before urllib can follow them; preserve proxy/TLS defaults."""

    def http_response(self, request: urllib.request.Request,
                      response: http.client.HTTPResponse) -> http.client.HTTPResponse:
        """Close rejected responses before any redirect machinery can run."""
        if response.code != 200:
            response.close()
            raise RuntimeError("original source server did not return HTTP 200")
        return response

    https_response = http_response


def download_original(url: str) -> bytes:
    """Fetch only the exact original locations, with TLS and no redirects."""
    allowed = {RECIPE_URL, *(row["url"] for row in SOURCE_ARCHIVES.values())}
    _require(url in allowed, "unreviewed source location")
    opener = urllib.request.build_opener(_ExactHTTP200())
    request = urllib.request.Request(url, headers={"User-Agent": "NIJA-isolated-source-verification"}, method="GET")
    with opener.open(request, timeout=30) as response:
        data = response.read(MAX_DOWNLOAD_BYTES + 1)
        _require(0 < len(data) <= MAX_DOWNLOAD_BYTES, "original source download size is invalid")
        return data


def verify_source(data: bytes, expected: dict) -> dict:
    """Verify all independently published archive digests before build execution."""
    _require(len(data) == expected["size"], "original source size changed")
    actual = {name: hashlib.new(name, data).hexdigest() for name in ("sha256", "sha3_256", "sha512")}
    _require(all(actual[name] == expected[name] for name in actual), "original source checksum changed")
    return {"size": len(data), **actual, "url": expected["url"]}


def experimental_recipe(original: bytes) -> bytes:
    """Change only explicit experimental identity after authenticating the recipe."""
    _require(hashlib.sha256(original).hexdigest() == RECIPE_SHA256, "upstream APKBUILD checksum changed")
    source = original.decode("utf-8")
    changes = {
        "pkgrel=0\n": "pkgrel=100\n",
        'pkgdesc="C library that implements an SQL database engine"\n':
            'pkgdesc="SQLite 3.54.1; NIJA experimental source rebuild for Alpine 3.24"\n',
    }
    for before, after in changes.items():
        _require(source.count(before) == 1, "upstream APKBUILD identity boundary changed")
        source = source.replace(before, after, 1)
    return source.encode("utf-8")


def acquire_sources(output: Path) -> None:
    """Create a fresh, reproducible recipe/source evidence set without running it."""
    output.mkdir(parents=True, exist_ok=False)
    original = download_original(RECIPE_URL)
    recipe = experimental_recipe(original)
    (output / "APKBUILD.upstream").write_bytes(original)
    (output / "APKBUILD").write_bytes(recipe)
    (output / "APKBUILD.patch").write_text("".join(difflib.unified_diff(
        original.decode().splitlines(keepends=True), recipe.decode().splitlines(keepends=True),
        fromfile="official-aports/APKBUILD", tofile="nija-experimental/APKBUILD",
    )), encoding="utf-8")
    sources = output / "sources"
    sources.mkdir()
    verified = {}
    for name, expected in SOURCE_ARCHIVES.items():
        data = download_original(expected["url"])
        verified[name] = verify_source(data, expected)
        (sources / name).write_bytes(data)
    with zipfile.ZipFile(sources / "sqlite-src-3540100.zip") as archive:
        tests = {cve: {"path": path, "sha256": hashlib.sha256(
            archive.read("sqlite-src-3540100/" + path)).hexdigest()}
            for cve, path in UPSTREAM_TESTS.items()}
    result = {
        "schema": "nija-experimental-sqlite-source-v1",
        "sqlite_version": SQLITE_VERSION,
        "expected_source_id": SOURCE_ID,
        "experimental_apk_version": APK_VERSION,
        "upstream_aports_commit": APORTS_COMMIT,
        "source_date_epoch": 1792184152,
        "reproducible_timestamp_scope": "Upstream aports commit time; actual hosted execution times are separate evidence.",
        "upstream_apkbuild_url": RECIPE_URL,
        "upstream_apkbuild_sha256": RECIPE_SHA256,
        "experimental_apkbuild_sha256": hashlib.sha256(recipe).hexdigest(),
        "archives": verified,
        "upstream_regressions_to_execute": tests,
        "abuild_check_function_executed": False,
        "upstream_recipe_check_disabled_reason": "The original autoconf archive has no make check target.",
        "separate_testfixture_scope": "Authentic canonical source tests; final installed library is checked separately.",
        "package_signer_scope": "Ephemeral CI build origin only; not an Alpine vendor or independent reviewer key.",
        "upstream_maintainer_scope": "Original recipe attribution is retained verbatim; it does not endorse this rebuild.",
        "revision_policy": "r100 is experiment-only and can outrank vendor r1-r99; explicit replacement review is required.",
        "production_upgrade_policy": False,
        "independent_source_review": False,
        "owner_release_approval": False,
    }
    (output / "source-verification.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


def inspect_signed_package(package: Path) -> dict:
    """Read real signed APK metadata/library bytes without extracting package paths."""
    expected_name = "sqlite-libs-" + APK_VERSION + ".apk"
    _require(package.name == expected_name and package.is_file() and not package.is_symlink(),
             "experimental SQLite package identity changed")
    signatures = []
    metadata = None
    libraries = {}
    # The pinned SQLite source uses its release number for the real file;
    # the runtime package retains only that file and the stable SONAME link.
    library_name = "libsqlite3.so." + SQLITE_VERSION
    library_path = "usr/lib/" + library_name
    soname_path = "usr/lib/libsqlite3.so.0"
    payload_files = set()
    with tarfile.open(package, mode="r:gz", ignore_zeros=True) as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            if name.startswith(".SIGN."):
                _require(member.isfile() and member.size == 512, "unexpected APK signature format")
                signatures.append(name)
            elif name == ".PKGINFO":
                _require(metadata is None and member.isfile() and member.size < 64 * 1024,
                         "duplicate or invalid APK metadata")
                metadata = archive.extractfile(member).read().decode("utf-8")
            elif not member.isdir():
                _require(name not in payload_files, "duplicate SQLite runtime payload")
                payload_files.add(name)
                if name == library_path:
                    _require(member.isfile() and 0 < member.size < 16 * 1024 * 1024,
                             "invalid SQLite library")
                    libraries[name] = hashlib.sha256(archive.extractfile(member).read()).hexdigest()
                elif name == soname_path:
                    _require(member.issym() and member.linkname == library_name,
                             "SQLite SONAME link does not target the pinned library")
                else:
                    raise RuntimeError("SQLite runtime package contains non-library payload")
    _require(signatures == [".SIGN.RSA256.nija-sqlite-ci.rsa.pub"], "APK lacks the expected SHA256 CI signature")
    _require(metadata is not None and len(libraries) == 1, "APK metadata/library inventory is incomplete")
    _require(payload_files == {library_path, soname_path}, "SQLite runtime package inventory is incomplete")
    fields = {}
    for line in metadata.splitlines():
        if " = " in line and not line.startswith("#"):
            key, value = line.split(" = ", 1)
            fields.setdefault(key, []).append(value)
    for key, expected in (("pkgname", "sqlite-libs"), ("pkgver", APK_VERSION),
                          ("origin", "sqlite"), ("arch", "x86_64"), ("packager", PACKAGER)):
        _require(fields.get(key) == [expected], "APK recorded identity differs: " + key)
    return {
        "package_file": package.name,
        "package_sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
        "pkginfo": fields,
        "signature_members": signatures,
        "payload_files": sorted(payload_files),
        "library_sha256": libraries,
        "signature_verification_scope": "Actual apk verify and apk add steps must succeed using the retained CI public key.",
        "vendor_binary": False,
        "independent_certification": False,
    }


def record_package(output: Path) -> None:
    """Retain the signed package's actual metadata after the package build."""
    package = output / "packages/nija-experimental/x86_64" / ("sqlite-libs-" + APK_VERSION + ".apk")
    record = inspect_signed_package(package)
    key = output / "nija-sqlite-ci.rsa.pub"
    _require(key.is_file() and not key.is_symlink(), "CI package public key is absent")
    record["ci_public_key_sha256"] = hashlib.sha256(key.read_bytes()).hexdigest()
    (output / "package-verification.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    """Acquire verified source or record a real experimental package."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("acquire", "package"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.mode == "acquire":
        acquire_sources(args.output)
    else:
        record_package(args.output)


if __name__ == "__main__":
    main()
