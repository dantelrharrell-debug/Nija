#!/usr/bin/env python3
"""Check an isolated candidate's dependencies and native runtime without trading."""

from __future__ import annotations

import _ssl
import argparse
import ast
import difflib
import hashlib
import http.client
import importlib.metadata
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import shutil
import sqlite3
import ssl
import sys
import sysconfig
import tarfile
import tempfile
import urllib.request
from urllib.parse import urlsplit


# Original PyPI source distributions for the unchanged musl source-build pins.
SOURCE_ARCHIVES = {
    "coinbase": ("2.1.0", "65ced674f3ecc0b51db1fdad83d7574c35fb82787ebae81479dc7fb6f40fdb54"),
    "psutil": ("7.1.3", "6c86281738d77335af7aec228328e944b30930899ea760ecf33a4dba66be5e74"),
    "krakenex": ("2.2.2", "3f7553c3295ce03c79a47701f3949066a64ab5d8656f9e97d13cf6bf22eacf7a"),
    "pykrakenapi": ("0.3.2", "2b5eca65397902769a2b9a95c549d0a061f1cd6ce0e012e034b719a805f7c5b6"),
    "scikit-learn": ("1.5.2", "b4237ed7b3fdd0a4882792e68ef2545d5baa50aca3bb45aa7df468138ad8f94d"),
    "xgboost": ("2.0.3", "505955b5d770f8217a049beecce79e04a93787371c06dfb4b2414fec9d496bf3"),
    "cryptography": ("50.0.0", "eeac2acb5a20ed25e0ad6d1df9891a520b78b404266b6d11778f25d5d691a6c9"),
    "psycopg2-binary": ("2.9.13", "e324ecf60f952d21dd11413b8bbed0951bbd99579a06fd06f28bfc37737cd373"),
}
SOURCE_URLS = {
    "coinbase": "https://files.pythonhosted.org/packages/5d/1f/d38b33ad501073b45a1735329c015c45d6ba8ddd16ab260d13cb7bd4b551/coinbase-2.1.0.tar.gz",
    "psutil": "https://files.pythonhosted.org/packages/e1/88/bdd0a41e5857d5d703287598cbf08dad90aed56774ea52ae071bae9071b6/psutil-7.1.3.tar.gz",
    "krakenex": "https://files.pythonhosted.org/packages/9a/b3/3e5edae73c8438602be16c2faa1126d720136e83af9980a4e73e1f0b4480/krakenex-2.2.2.tar.gz",
    "pykrakenapi": "https://files.pythonhosted.org/packages/3b/00/8701c99d0e936cc9389a241cb72ebf7cd429ceea00504860fff220408e9e/pykrakenapi-0.3.2.tar.gz",
    "scikit-learn": "https://files.pythonhosted.org/packages/37/59/44985a2bdc95c74e34fef3d10cb5d93ce13b0e2a7baefffe1b53853b502d/scikit_learn-1.5.2.tar.gz",
    "xgboost": "https://files.pythonhosted.org/packages/53/4a/316018e4d5d47f2a671d89e2ee5a8b6686689e7576258929b222b07aa097/xgboost-2.0.3.tar.gz",
    "cryptography": "https://files.pythonhosted.org/packages/de/41/6cbdcf9142d00fe82836fbb51e503e58088575cf7a0fe1dbff6695bf0840/cryptography-50.0.0.tar.gz",
    "psycopg2-binary": "https://files.pythonhosted.org/packages/ed/76/7b4383014be0fcc6c1c0e24292845a14e1672cf17fca62ca0a2bd5f4563d/psycopg2_binary-2.9.13.tar.gz",
}
# PEP 517 isolation has its own constraints; runtime -c does not cover it.
BUILD_ARCHIVES = {
    "maturin": ("1.16.0", "837db2f4d93d4899c3ac393fb3cc9eebf35b6002336e5d574f4a4fb6c49fe283",
                "https://files.pythonhosted.org/packages/0a/dc/e77f490557cb5e045a75c3d18a7965425ac576235c970dfff4d903eb2c74/maturin-1.16.0-py3-none-manylinux2010_x86_64.manylinux_2_12_x86_64.musllinux_1_1_x86_64.whl"),
    "cffi": ("2.0.0", "5fed36fccc0612a53f1d4d9a816b50a36702c28a2aa880cb8a122b3466638743",
             "https://files.pythonhosted.org/packages/0b/28/dd0967a76aab36731b6ebfe64dec4e981aff7e0608f60c2d46b46982607d/cffi-2.0.0-cp311-cp311-musllinux_1_2_x86_64.whl"),
    "setuptools": ("84.1.0", "5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9",
                   "https://files.pythonhosted.org/packages/18/02/b4bbb90f8f29e334898ff45c6d9b1fffaa6f378017052b3023a06262b5f7/setuptools-84.1.0-py3-none-any.whl"),
    "pycparser": ("2.23", "e5c6e8d3fbad53479cab09ac03729e0a9faf2bee3db8208a550daf5af81a5934",
                  "https://files.pythonhosted.org/packages/a0/e3/59cd50310fc9b59512193629e1984c1f95e5c8ae6e5d8c69532ccc65a7fe/pycparser-2.23-py3-none-any.whl"),
}
SQLITE_SOURCE_ID = "2026-10-16 14:45:20 555e07ef33f69a0957d24d8e555b702464a131d6f1607f4c3c1e4551e8e6ca76"
PIP_VERSION = "26.3"
PIP_SHA256 = "f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13"
PIP_URL = "https://files.pythonhosted.org/packages/07/25/ee8c38ae72d66b844ce8eb9711ba905dba21ca1a8a0c960057c41cd23337/pip-26.3-py3-none-any.whl"
XGBOOST_DIRECTORY = Path("/opt/nija-xgboost-backport")
XGBOOST_MEMBER = "xgboost-2.0.3/cpp_src/src/common/io.cc"
XGBOOST_ORIGINAL_MEMBER_SHA256 = "22f56516c3a69a417b5308022a5ef031944065b20691193dbe8abc2cbbb4790f"
XGBOOST_PATCHED_MEMBER_SHA256 = "2dbc1b272edace6013fea93c4fbeea3e4073b91da91d640c4709d9d5dfe04428"
XGBOOST_DERIVED_SHA256 = "843b0145d6333d4ea7584ce62d9bb63718b7cea8e1e98b08b3cb0d463bc371bb"
XGBOOST_PATCH_SHA256 = "eaea102dc5ea8ab0d89e9d8c4e2276d6760420d1cec8442caffbb1d80b10419e"
XGBOOST_UPSTREAM_COMMIT = "4503555274e497066bd7b8a89d85a4cb97e910de"
XGBOOST_DERIVED_NAME = "xgboost-2.0.3-nija-mmap-backport.tar"
XGBOOST_OLD_CALL = b"mmap64(nullptr, view_size, prot, MAP_PRIVATE, fd, view_start)"
XGBOOST_NEW_CALL = b"mmap(nullptr, view_size, prot, MAP_PRIVATE, fd, view_start)"
# Compile and run against the actual candidate musl before the long pip build.
# The sparse offset exercises the 64-bit off_t contract without large disk use.
XGBOOST_MMAP_PROBE = r'''#include <sys/mman.h>
#include <sys/types.h>
#include <unistd.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#if !defined(__linux__) || defined(__GLIBC__)
#error "This isolated probe requires the candidate Linux musl headers"
#endif
static_assert(sizeof(off_t) == 8 && static_cast<off_t>(-1) < 0);
static_assert(sizeof(size_t) == 8);
int main() {
  char path[] = "/tmp/nija-mmap-probe-XXXXXX";
  int fd = mkstemp(path);
  if (fd < 0) return 1;
  unlink(path);
  const off_t offset = (off_t{1} << 33) + 17;
  const char expected[] = "nija";
  if (ftruncate(fd, offset + sizeof(expected)) != 0 ||
      pwrite(fd, expected, sizeof(expected), offset) != static_cast<ssize_t>(sizeof(expected))) {
    close(fd); return 2;
  }
  const long alignment = sysconf(_SC_PAGESIZE);
  if (alignment <= 0) { close(fd); return 3; }
  const size_t view_start = offset / alignment * alignment;
  const size_t view_size = sizeof(expected) + offset - view_start;
  const int prot = PROT_READ;
  auto ptr = reinterpret_cast<unsigned char*>(mmap(nullptr, view_size, prot, MAP_PRIVATE, fd, view_start));
  if (ptr == MAP_FAILED) { close(fd); return 4; }
  const bool matches = memcmp(ptr + (offset - view_start), expected, sizeof(expected)) == 0;
  const int unmapped = munmap(ptr, view_size);
  close(fd);
  if (!matches || unmapped != 0) return 5;
  puts("{\"musl_mmap_probe\":\"passed\",\"off_t_bits\":64,\"sparse_offset\":8589934609}");
  return 0;
}
'''


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class _SourceHTTP200(urllib.request.HTTPErrorProcessor):
    """Reject source redirects before following them; retain default proxy/TLS."""

    def http_response(self, request: urllib.request.Request,
                      response: http.client.HTTPResponse) -> http.client.HTTPResponse:
        """Close rejected responses and accept only the original successful URL."""
        if response.code != 200:
            response.close()
            raise RuntimeError("original XGBoost source server did not return HTTP 200")
        return response

    https_response = http_response


def derive_xgboost_source(original: bytes) -> tuple[bytes, bytes, dict]:
    """Backport one authenticated upstream call, retaining every other payload."""
    original_digest = hashlib.sha256(original).hexdigest()
    _require(original_digest == SOURCE_ARCHIVES["xgboost"][1], "original XGBoost archive checksum changed")
    output = io.BytesIO()
    inventory = {}
    patch = None
    with tarfile.open(fileobj=io.BytesIO(original), mode="r:gz") as source, \
            tarfile.open(fileobj=output, mode="w", format=tarfile.PAX_FORMAT) as derived:
        for member in sorted(source.getmembers(), key=lambda row: row.name):
            path = PurePosixPath(member.name)
            _require(member.isfile() and not path.is_absolute() and ".." not in path.parts
                     and path.parts[0] == "xgboost-2.0.3" and member.name not in inventory
                     and 0 <= member.size <= 8 * 1024 * 1024,
                     "original XGBoost archive member boundary changed")
            payload = source.extractfile(member).read()
            before = hashlib.sha256(payload).hexdigest()
            if member.name == XGBOOST_MEMBER:
                _require(before == XGBOOST_ORIGINAL_MEMBER_SHA256 and payload.count(XGBOOST_OLD_CALL) == 1,
                         "original XGBoost mmap call boundary changed")
                patched = payload.replace(XGBOOST_OLD_CALL, XGBOOST_NEW_CALL, 1)
                _require(hashlib.sha256(patched).hexdigest() == XGBOOST_PATCHED_MEMBER_SHA256,
                         "derived XGBoost member checksum changed")
                patch = "".join(difflib.unified_diff(
                    payload.decode().splitlines(keepends=True), patched.decode().splitlines(keepends=True),
                    fromfile="official-pypi/" + member.name, tofile="nija-experimental/" + member.name,
                )).encode()
                payload = patched
            inventory[member.name] = {"original_sha256": before,
                                       "derived_sha256": hashlib.sha256(payload).hexdigest()}
            target = tarfile.TarInfo(member.name)
            target.mode, target.mtime, target.size = member.mode, 1725176850, len(payload)
            derived.addfile(target, io.BytesIO(payload))
    data = output.getvalue()
    _require(patch is not None and hashlib.sha256(patch).hexdigest() == XGBOOST_PATCH_SHA256,
             "XGBoost portability patch checksum changed")
    _require(hashlib.sha256(data).hexdigest() == XGBOOST_DERIVED_SHA256,
             "derived XGBoost archive checksum changed")
    result = {
        "schema": "nija-experimental-xgboost-mmap-backport-v1", "version": "2.0.3",
        "original_url": SOURCE_URLS["xgboost"], "original_sha256": original_digest,
        "derived_archive": XGBOOST_DERIVED_NAME, "derived_sha256": XGBOOST_DERIVED_SHA256,
        "patch_sha256": XGBOOST_PATCH_SHA256, "upstream_commit": XGBOOST_UPSTREAM_COMMIT,
        "upstream_fix_url": "https://github.com/dmlc/xgboost/commit/" + XGBOOST_UPSTREAM_COMMIT,
        "backport_scope": "Only the mmap64-to-mmap call; unrelated upstream poll.h/comment changes excluded.",
        "archive_format": "Uncompressed deterministic PAX tar; original member modes and payload inventory retained.",
        "archive_header_timestamp": 1725176850,
        "timestamp_scope": "Upstream fix commit time; not the actual build or acquisition time.",
        "member_count": len(inventory), "member_hashes": inventory,
        "upstream_original_binary": False, "independent_certification": False,
        "production_deployment_authorized": False,
    }
    return data, patch, result


def prepare_xgboost_source(output: Path) -> None:
    """Acquire and verify original bytes before producing a labelled local sdist."""
    output.mkdir(parents=True, exist_ok=False)
    opener = urllib.request.build_opener(_SourceHTTP200())
    request = urllib.request.Request(SOURCE_URLS["xgboost"], method="GET")
    with opener.open(request, timeout=30) as response:
        original = response.read(2 * 1024 * 1024 + 1)
        _require(0 < len(original) <= 2 * 1024 * 1024, "original XGBoost source size is invalid")
    derived, patch, evidence = derive_xgboost_source(original)
    (output / "xgboost-2.0.3.upstream.tar.gz").write_bytes(original)
    (output / XGBOOST_DERIVED_NAME).write_bytes(derived)
    (output / "mmap-backport.patch").write_bytes(patch)
    (output / "mmap-probe.cc").write_text(XGBOOST_MMAP_PROBE, encoding="utf-8")
    (output / "source-verification.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


def verify_xgboost_source(directory: Path) -> dict:
    """Recompute the original-to-derived chain; never mislabel a file URL as PyPI."""
    names = ("xgboost-2.0.3.upstream.tar.gz", XGBOOST_DERIVED_NAME, "mmap-backport.patch",
             "mmap-probe.cc", "source-verification.json")
    _require(directory.is_dir() and not directory.is_symlink(), "XGBoost provenance directory changed")
    for name in names:
        path = directory / name
        _require(path.is_file() and not path.is_symlink(), "XGBoost provenance artifact is absent or linked")
    data, patch, expected = derive_xgboost_source((directory / names[0]).read_bytes())
    _require((directory / XGBOOST_DERIVED_NAME).read_bytes() == data and
             (directory / "mmap-backport.patch").read_bytes() == patch and
             (directory / "mmap-probe.cc").read_text() == XGBOOST_MMAP_PROBE and
             json.loads((directory / "source-verification.json").read_text()) == expected,
             "XGBoost original, derived source or provenance changed")
    return expected


def _site_packages() -> None:
    """Expose packages without executing site hooks or importing the trading app."""
    for name in ("purelib", "platlib"):
        path = sysconfig.get_paths()[name]
        if path not in sys.path:
            sys.path.append(path)


def verify_pins(requirements: Path, *, after_build: bool = False) -> dict[str, str]:
    """Verify every direct runtime pin is present at its unchanged version."""
    installed = {}
    for line in requirements.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)(?:\[[^]]+\])?==([^\s]+)", line)
        _require(match is not None, "runtime requirement is not an exact pin")
        name, expected = match.groups()
        if after_build and _canonical(name) == "setuptools":
            _require(expected == BUILD_ARCHIVES["setuptools"][0], "build-only setuptools pin changed")
            continue
        actual = importlib.metadata.version(name)
        _require(actual == expected, "installed runtime dependency differs from its pin: " + name)
        installed[_canonical(name)] = actual
    _require(bool(installed), "runtime pin inventory is empty")
    return installed


def verify_pip_bootstrap(report: dict, requirements: str, installed_version: str) -> dict[str, str]:
    """Bind the active installer to the original wheel checked before execution."""
    rows = report.get("install")
    _require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict),
             "pip bootstrap installation report is missing or ambiguous")
    row = rows[0]
    metadata, download = row.get("metadata", {}), row.get("download_info", {})
    _require(metadata.get("name") == "pip" and metadata.get("version") == PIP_VERSION
             and installed_version == PIP_VERSION, "pip bootstrap version differs from its reviewed pin")
    _require(download.get("url") == PIP_URL and
             download.get("archive_info", {}).get("hashes", {}).get("sha256") == PIP_SHA256,
             "pip bootstrap archive URL or checksum changed")
    _require(requirements == "pip @ " + PIP_URL + " --hash=sha256:" + PIP_SHA256 + "\n",
             "pip bootstrap pre-execution hash requirement changed")
    return {"version": PIP_VERSION, "url": PIP_URL, "sha256": PIP_SHA256}


def installed_pip_bootstrap() -> dict[str, str]:
    """Check the actual canonical interpreter and retained acquisition evidence."""
    _site_packages()
    return verify_pip_bootstrap(
        json.loads(Path("/opt/nija-pip-bootstrap.json").read_text()),
        Path("/opt/nija-pip-bootstrap-requirements.txt").read_text(),
        importlib.metadata.version("pip"),
    )


def verify_build_only_pip(root: Path, active_modules: tuple[str, ...],
                          entry_points: tuple[str, ...]) -> dict[str, str]:
    """Require provenance and exclude installer software from the runtime."""
    _require(not active_modules and not entry_points,
             "build-only installer entered the runtime")
    evidence = root / "opt"
    receipt = json.loads((evidence / "nija-pip-bootstrap-verification.json").read_text())
    audited = verify_pip_bootstrap(
        json.loads((evidence / "nija-pip-bootstrap.json").read_text()),
        (evidence / "nija-pip-bootstrap-requirements.txt").read_text(),
        receipt.get("version"),
    )
    _require(receipt == audited, "retained pip bootstrap evidence disagrees")
    return {**audited, "scope": "build-only"}


def write_source_constraints(output: Path, xgboost_directory: Path = XGBOOST_DIRECTORY) -> None:
    """Make pip verify known source bytes before running any source build code."""
    _require(set(SOURCE_ARCHIVES) == set(SOURCE_URLS), "source URL coverage is incomplete")
    verify_xgboost_source(xgboost_directory)
    lines = []
    for name, (version, digest) in SOURCE_ARCHIVES.items():
        url = SOURCE_URLS[name]
        location = urlsplit(url)
        _require(location.scheme == "https" and location.netloc == "files.pythonhosted.org"
                 and not location.query and not location.fragment,
                 "source distribution URL is not the reviewed PyPI location")
        _require(re.fullmatch(r"[0-9a-f]{64}", digest) is not None,
                 "source distribution SHA256 is invalid")
        _require(location.path.endswith("-" + version + ".tar.gz"), "source archive version changed")
        if name == "xgboost":
            url = (xgboost_directory.resolve() / XGBOOST_DERIVED_NAME).as_uri()
            digest = XGBOOST_DERIVED_SHA256
        lines.append(name + " @ " + url + "#sha256=" + digest)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_build_constraints(output: Path) -> None:
    """Pin and hash cryptography's isolated build backend and its dependencies."""
    lines = []
    for name, (version, digest, url) in BUILD_ARCHIVES.items():
        location = urlsplit(url)
        _require(location.scheme == "https" and location.netloc == "files.pythonhosted.org"
                 and not location.query and not location.fragment,
                 "build backend URL is not the reviewed PyPI location")
        _require(re.fullmatch(r"[0-9a-f]{64}", digest) is not None and
                 location.path.endswith(".whl") and ("/" + name + "-" + version + "-") in location.path,
                 "build backend identity changed")
        lines.append(name + " @ " + url + "#sha256=" + digest)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def verify_source_archives(report: dict, xgboost_directory: Path = XGBOOST_DIRECTORY) -> dict[str, dict[str, str]]:
    """Distinguish original PyPI sources from the authenticated XGBoost backport."""
    rows = report.get("install")
    _require(isinstance(rows, list) and bool(rows), "pip installation report is empty")
    verified = {}
    for row in rows:
        name = _canonical(row["metadata"]["name"])
        download = row["download_info"]
        location = urlsplit(download["url"])
        digest = download.get("archive_info", {}).get("hashes", {}).get("sha256", "")
        if name == "xgboost":
            expected_url = (xgboost_directory.resolve() / XGBOOST_DERIVED_NAME).as_uri()
            _require(name not in verified and row["metadata"]["version"] == "2.0.3" and
                     download["url"].split("#", 1)[0] == expected_url and digest == XGBOOST_DERIVED_SHA256,
                     "XGBoost install is not the exact reviewed local portability backport")
            provenance = verify_xgboost_source(xgboost_directory)
            verified[name] = {"version": "2.0.3", "sha256": digest, "url": download["url"],
                              "source_kind": "NIJA experimental derived source; not original PyPI bytes",
                              "original_sha256": provenance["original_sha256"],
                              "upstream_commit": provenance["upstream_commit"]}
            continue
        _require(
            location.scheme == "https" and location.hostname == "files.pythonhosted.org"
            and location.username is None and location.password is None
            and re.fullmatch(r"[0-9a-f]{64}", digest) is not None,
            "dependency acquisition lacks the expected public PyPI archive hash",
        )
        if name not in SOURCE_ARCHIVES:
            continue
        version, expected = SOURCE_ARCHIVES[name]
        _require(name not in verified, "duplicate source distribution installation")
        _require(row["metadata"]["version"] == version and digest == expected,
                 "native source distribution differs from its reviewed pin: " + name)
        _require(download["url"].split("#", 1)[0] == SOURCE_URLS[name],
                 "native source distribution URL differs from its constraint: " + name)
        verified[name] = {"version": version, "sha256": digest, "url": download["url"]}
    _require(set(verified) == set(SOURCE_ARCHIVES), "source-build coverage is incomplete")
    return verified


def verified_setuptools_wheel(report: dict) -> dict[str, str]:
    """Bind the installed build backend to the reviewed universal wheel."""
    rows = [row for row in report["install"]
            if _canonical(row["metadata"]["name"]) == "setuptools"]
    _require(len(rows) == 1, "setuptools acquisition provenance missing or duplicated")
    item, = rows
    version, digest, url = BUILD_ARCHIVES["setuptools"]
    info = item["download_info"]
    _require(item["metadata"]["version"] == version and info["url"] == url
             and info["archive_info"]["hashes"]["sha256"] == digest,
             "setuptools differs from the reviewed build backend wheel")
    return {"scope": "build-only", "version": version, "sha256": digest, "url": url}


def verify_setuptools_absent() -> None:
    """Require both distribution metadata and importable tooling to be absent."""
    try:
        importlib.metadata.distribution("setuptools")
    except importlib.metadata.PackageNotFoundError:
        pass
    else:
        raise RuntimeError("setuptools distribution entered the runtime")
    for name in ("setuptools", "_distutils_hack", "pkg_resources"):
        _require(name not in sys.modules and importlib.util.find_spec(name) is None,
                 "setuptools build artifact entered the runtime")


def verify_normal_site_imports() -> dict:
    """Imports only, in a network-disabled candidate container with normal site."""
    _require(not sys.flags.no_site and "site" in sys.modules, "normal site initialization required")
    for name, wanted in (("NIJA_DEFER_RUNTIME_SITE_HOOKS", "1"), ("LIVE_TRADING", "false"),
                         ("NIJA_RUNTIME_EXECUTION_AUTHORITY", "0"), ("NIJA_RUNTIME_TRADING_STATE", "OFF")):
        _require(os.environ.get(name) == wanted, "isolated runtime flags missing")
    verify_setuptools_absent()
    modules = ("sqlalchemy", "flask", "redis", "psycopg2", "cryptography", "sqlite3")
    for name in modules:
        importlib.import_module(name)
    return {"normal_site": True, "setuptools_absent": True, "tested_imports": list(modules),
            "engine_started": False}


def verify_build() -> None:
    """Retain the dependency/source checks from the intermediate build stage."""
    _site_packages()
    requirements = Path("/app/requirements.txt")
    report_path = Path("/opt/nija-pip-install.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    crypto_library = cryptography_library()
    psycopg_extension = psycopg_library()
    result = {
        "runtime_pins": verify_pins(requirements),
        "setuptools_builder": verified_setuptools_wheel(report),
        "pip_installer": installed_pip_bootstrap(),
        "verified_source_archives": verify_source_archives(report),
        "requirements_sha256": hashlib.sha256(requirements.read_bytes()).hexdigest(),
        "pip_report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        "build_constraints_sha256": hashlib.sha256(Path("/opt/nija-build-constraints.txt").read_bytes()).hexdigest(),
        "cryptography_build": "Hash-checked 50.0.0 source; original Cargo.lock; dynamic signed system OpenSSL.",
        "cryptography_extension": str(crypto_library),
        "cryptography_extension_sha256": hashlib.sha256(crypto_library.read_bytes()).hexdigest(),
        "psycopg_build": "Hash-checked 2.9.13 source; dynamic signed libpq 18.7-r0 and system OpenSSL.",
        "psycopg_extension": str(psycopg_extension),
        "psycopg_extension_sha256": hashlib.sha256(psycopg_extension.read_bytes()).hexdigest(),
        "xgboost_build": "2.0.3 with the authenticated upstream mmap portability call backport; derived source retained.",
        "xgboost_source_sha256": XGBOOST_DERIVED_SHA256,
        "xgboost_library_sha256": hashlib.sha256(xgboost_library().read_bytes()).hexdigest(),
        "production_certification": False,
    }
    Path("/opt/nija-source-build-verification.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8",
    )


def prepare_startup_probe(output: Path) -> None:
    """Reuse the existing isolated shell-front-door test without new credentials."""
    root = Path(__file__).resolve().parents[1]
    source = root / "tests/test_render_container_startup.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    values = [ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign) and
              any(isinstance(target, ast.Name) and target.id == "CONTAINER_PROBE"
                  for target in node.targets)]
    _require(len(values) == 1 and isinstance(values[0], str), "existing isolated startup probe changed")
    output.write_text(values[0], encoding="utf-8")


def verify_system_openssl(version: tuple[int, ...]) -> None:
    """Accept only the reviewed, patched 3.5 branch from either supported tuple format."""
    if len(version) == 3:
        major, minor, patch = version
    elif len(version) == 5:
        major, minor, fix, patch, status = version
        _require(fix == 0 and status == 0, "OpenSSL version tuple is not a final 3-part release")
    else:
        raise RuntimeError("OpenSSL version tuple format is unrecognized")
    _require((major, minor) == (3, 5) and patch >= 10,
             "reviewed OpenSSL 3.5 security update is absent or its branch changed")


def cryptography_library() -> Path:
    """Locate the actual source-built extension for ELF dependency inspection."""
    _site_packages()
    from cryptography.hazmat.bindings import _rust

    path = Path(_rust.__file__).resolve()
    _require(path.is_file() and path.is_relative_to("/usr/local/lib/python3.11/site-packages"),
             "cryptography extension location changed")
    return path


def psycopg_library() -> Path:
    """Locate the actual source-built PostgreSQL adapter without connecting it."""
    _site_packages()
    from psycopg2 import _psycopg

    path = Path(_psycopg.__file__).resolve()
    _require(path.is_file() and path.is_relative_to("/usr/local/lib/python3.11/site-packages"),
             "psycopg extension location changed")
    return path


def xgboost_library() -> Path:
    """Locate the source-built native library without invoking NIJA code."""
    _site_packages()
    import xgboost.core

    path = Path(xgboost.core._LIB._name).resolve()
    _require(path.is_file() and path.is_relative_to("/usr/local/lib/python3.11/site-packages/xgboost"),
             "XGBoost native library location changed")
    return path


def verify_libpq_versions(compiled: int, runtime: int) -> None:
    """Require headers and actual libpq to match the reviewed signed package."""
    _require(type(compiled) is int and type(runtime) is int and compiled == runtime == 180007,
             "psycopg libpq headers/runtime differ from the reviewed PostgreSQL 18.7 package")


def installed_apk_package_versions(installed_db: str, package_names: set[str]) -> dict[str, str]:
    """Read exact installed APK versions from the final image package database."""
    versions = {}
    for block in installed_db.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if line.startswith(("P:", "V:")):
                fields[line[:1]] = line[2:]
        name = fields.get("P")
        if name in package_names:
            _require(name not in versions and bool(fields.get("V")),
                     "installed APK package record is missing or duplicated: " + name)
            versions[name] = fields["V"]
    _require(set(versions) == package_names, "required installed APK package is absent")
    return versions


def verify_runtime_openssl_text(version: str) -> tuple[int, int, int]:
    """Require a reviewed OpenSSL release reported by a loaded library."""
    match = re.fullmatch(r"OpenSSL ([0-9]+)\.([0-9]+)\.([0-9]+)(?: [A-Za-z0-9 ]+)?", version)
    _require(match is not None, "runtime OpenSSL identity is unrecognized")
    components = tuple(int(item) for item in match.groups())
    verify_system_openssl(components)
    return components


def verify_python_openssl(version: str, version_info: tuple[int, ...]) -> tuple[int, int, int]:
    """Cross-check CPython 3.11's five-field tuple against the runtime version text."""
    _require(isinstance(version_info, tuple) and len(version_info) == 5 and
             all(type(component) is int and 0 <= component <= 255 for component in version_info),
             "system OpenSSL version tuple is malformed")
    major, minor, patch = verify_runtime_openssl_text(version)
    # CPython 3.11 splits OpenSSL 3's 0xMNN00PP0 encoding using legacy fields.
    _require(version_info == (major, minor, 0, patch, 0), "Python OpenSSL version evidence disagrees")
    return major, minor, patch


def loaded_library_hashes(maps: str, prefix: str) -> dict[str, str]:
    """Bind loaded bytes and reject private hashed copies of an OS library family."""
    family = prefix.split(".so", 1)[0]
    _require(family in {"libsqlite3", "libssl", "libcrypto", "libpq"}, "unreviewed native library family")
    paths = set()
    for line in maps.splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) == 6 and Path(fields[5]).name.startswith(family):
            path = Path(fields[5]).resolve()
            _require(path.is_file() and path.is_relative_to("/usr/lib"),
                     "native library is not supplied by the signed OS package: " + prefix)
            paths.add(path)
    _require(len(paths) == 1, "loaded native library inventory is ambiguous: " + prefix)
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def verify_sqlite_identity(package: dict, source_id: str, version: str,
                           loaded: dict[str, str], installed_db: str) -> None:
    """Require actual SQLite source, APK metadata and loaded bytes to agree."""
    _require(version == "3.54.1" and source_id == SQLITE_SOURCE_ID, "SQLite runtime source identity changed")
    _require(package.get("pkginfo", {}).get("pkgver") == ["3.54.1-r100"] and
             package.get("pkginfo", {}).get("pkgname") == ["sqlite-libs"], "SQLite APK metadata changed")
    expected = package.get("library_sha256", {})
    _require(len(loaded) == 1 and len(expected) == 1 and
             set(loaded.values()) == set(expected.values()), "loaded SQLite differs from its signed package")
    blocks = [block for block in installed_db.split("\n\n") if "P:sqlite-libs" in block.splitlines()]
    _require(len(blocks) == 1 and "V:3.54.1-r100" in blocks[0].splitlines(),
             "normal APK installed-package database does not record the candidate SQLite")


def verify_runtime() -> dict:
    """Exercise native libraries and synthetic local durability without a broker."""
    _require(os.getuid() == 1000 and 1000 in os.getgroups(), "Render identity/group boundary changed")
    identity = pwd.getpwuid(os.getuid())
    _require(identity.pw_dir == "/home/nija" and identity.pw_shell == "/bin/bash", "Render shell identity changed")
    _require(sys.version_info[:3] == (3, 11, 18), "candidate interpreter changed")
    _require(Path(sys.executable).resolve() == Path("/usr/local/bin/python3.11"), "canonical interpreter path changed")
    python_openssl = verify_python_openssl(ssl.OPENSSL_VERSION, ssl.OPENSSL_VERSION_INFO)
    openssl_apk_versions = installed_apk_package_versions(
        Path("/lib/apk/db/installed").read_text(encoding="utf-8"), {"libcrypto3", "libssl3"},
    )
    _require(all(version.startswith("3.5.10-r") for version in openssl_apk_versions.values()),
             "final-stage OpenSSL APK packages differ from the reviewed 3.5.10 release")
    _require(shutil.which("sqlite3") is None, "SQLite CLI entered the candidate runtime")
    _require(not any(Path("/app").rglob(".render-*")), "protected artifact entered the candidate")
    _require(not Path("/opt/nija-build-tools").exists(), "build-tool environment entered the runtime")
    for binary in ("gcc", "g++", "cmake", "ninja", "git", "cargo", "rustc", "abuild", "pg_config"):
        _require(shutil.which(binary) is None, "unneeded build/server binary entered the runtime: " + binary)
    _require(shutil.which("redis-cli") is not None, "Redis recovery diagnostic utility is absent")
    for flag, expected in (("NIJA_RUNTIME_EXECUTION_AUTHORITY", "0"),
                           ("NIJA_RUNTIME_TRADING_STATE", "OFF"),
                           ("LIVE_TRADING", "false")):
        _require(os.environ.get(flag) == expected, "isolated execution boundary is absent")
    for variable in ("KRAKEN_API_KEY", "KRAKEN_API_SECRET", "COINBASE_API_KEY", "COINBASE_API_SECRET",
                     "KRAKEN_PLATFORM_API_KEY", "KRAKEN_PLATFORM_API_SECRET", "REDIS_URL"):
        _require(not os.environ.get(variable), "production credential was supplied to an isolated probe")
    _site_packages()
    verify_setuptools_absent()
    pins = verify_pins(Path("/app/requirements.txt"), after_build=True)
    active_modules = tuple(name for name in ("pip", "ensurepip")
                           if importlib.util.find_spec(name) is not None)
    entry_points = tuple(name for name in ("pip", "pip3", "pip3.11") if shutil.which(name))
    try:
        importlib.metadata.distribution("pip")
    except importlib.metadata.PackageNotFoundError:
        pass
    else:
        active_modules += ("pip metadata",)
    pip_installer = verify_build_only_pip(Path("/"), active_modules, entry_points)
    _require(pip_installer["version"] == PIP_VERSION, "build installer version changed")

    import numpy as np
    import pandas as pd
    import psycopg2
    import redis
    from cryptography.hazmat.backends.openssl.backend import backend
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from sklearn.linear_model import LogisticRegression
    import xgboost as xgb

    crypto_openssl = backend.openssl_version_text()
    crypto_components = verify_runtime_openssl_text(crypto_openssl)
    _require(crypto_components == python_openssl, "OpenSSL implementations use different packages")
    crypto_library = cryptography_library()
    crypto_digest = hashlib.sha256(crypto_library.read_bytes()).hexdigest()
    build_verification = json.loads(Path("/opt/nija-source-build-verification.json").read_text())
    installer_report = json.loads(Path("/opt/nija-pip-install.json").read_text())
    setuptools_builder = verified_setuptools_wheel(installer_report)
    _require(build_verification.get("setuptools_builder") == setuptools_builder,
             "build backend receipt changed")
    _require(build_verification.get("runtime_pins") == {**pins, "setuptools": setuptools_builder["version"]},
             "runtime differs from the original pin inventory beyond build-only setuptools")
    _require(crypto_digest == build_verification.get("cryptography_extension_sha256"),
             "cryptography extension changed after ELF linkage verification")
    linkage = Path("/opt/nija-cryptography-linkage.txt").read_text()
    _require(all("Shared library: [" + name + "]" in linkage for name in ("libssl.so.3", "libcrypto.so.3")),
             "cryptography is not dynamically linked to the recorded system OpenSSL")
    psycopg_extension = psycopg_library()
    psycopg_digest = hashlib.sha256(psycopg_extension.read_bytes()).hexdigest()
    _require(psycopg_digest == build_verification.get("psycopg_extension_sha256"),
             "psycopg extension changed after ELF linkage verification")
    psycopg_linkage = Path("/opt/nija-psycopg-linkage.txt").read_text()
    _require("Shared library: [libpq.so.5]" in psycopg_linkage and "psycopg2_binary.libs" not in psycopg_linkage,
             "psycopg is linked to a private bundled libpq")
    libpq_linkage = Path("/opt/nija-libpq-linkage.txt").read_text()
    _require(all("Shared library: [" + name + "]" in libpq_linkage for name in ("libssl.so.3", "libcrypto.so.3")),
             "libpq is not linked to the recorded system OpenSSL")
    libpq_compiled, libpq_runtime = psycopg2.__libpq_version__, psycopg2.extensions.libpq_version()
    verify_libpq_versions(libpq_compiled, libpq_runtime)
    _require(psycopg2.extensions.parse_dsn("dbname=synthetic connect_timeout=1") ==
             {"dbname": "synthetic", "connect_timeout": "1"}, "libpq offline connection-string parser failed")
    maps = Path("/proc/self/maps").read_text(encoding="utf-8")
    # Match the complete library family, including auditwheel's hashed private
    # names. Looking only for "libssl.so" would miss "libssl-<hash>.so.1.1".
    native_libraries = {name: loaded_library_hashes(maps, name) for name in
                        ("libsqlite3.so", "libssl.so", "libcrypto.so", "libpq.so")}
    python_ssl_linkage = {
        "libssl": native_libraries["libssl.so"],
        "libcrypto": native_libraries["libcrypto.so"],
    }
    sqlite_package = json.loads(Path("/opt/nija-sqlite-backport/package-verification.json").read_text())
    with sqlite3.connect(":memory:") as identity_db:
        sqlite_source_id = identity_db.execute("SELECT sqlite_source_id()").fetchone()[0]
        sqlite_options = sorted(row[0] for row in identity_db.execute("PRAGMA compile_options"))
    verify_sqlite_identity(sqlite_package, sqlite_source_id, sqlite3.sqlite_version,
                           native_libraries["libsqlite3.so"], Path("/lib/apk/db/installed").read_text())
    _require({"ENABLE_FTS5", "ENABLE_SESSION", "ENABLE_PREUPDATE_HOOK"}.issubset(sqlite_options),
             "SQLite security-regression features are absent")

    matrix = np.array([[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]])
    targets = np.array([0, 0, 1, 1])
    _require(pd.DataFrame(matrix).shape == (4, 2), "pandas native compatibility failed")
    _require(np.allclose(np.linalg.solve(np.eye(2), np.ones(2)), np.ones(2)), "NumPy linear algebra failed")
    regression = LogisticRegression(random_state=0).fit(matrix, targets)
    _require(np.isfinite(regression.predict_proba(matrix)).all(), "scikit-learn native execution failed")
    data = xgb.DMatrix(matrix, label=targets)
    model = xgb.train({"objective": "binary:logistic", "max_depth": 1, "nthread": 1, "seed": 0},
                      data, num_boost_round=2)
    _require(np.isfinite(model.predict(data)).all(), "XGBoost native execution failed")
    xgboost_digest = hashlib.sha256(xgboost_library().read_bytes()).hexdigest()
    _require(xgboost_digest == build_verification.get("xgboost_library_sha256") and
             build_verification.get("xgboost_source_sha256") == XGBOOST_DERIVED_SHA256,
             "XGBoost native library differs from the verified backport build")
    verify_xgboost_source(XGBOOST_DIRECTORY)
    # CPU external-memory pages exercise the actual mmap path changed upstream.
    with tempfile.TemporaryDirectory(prefix="nija-xgboost-mmap-") as directory:
        source = Path(directory) / "synthetic.libsvm"
        source.write_text("0 0:0 1:0\n0 0:0 1:1\n1 0:1 1:0\n1 0:1 1:1\n", encoding="utf-8")
        external = xgb.DMatrix(str(source) + "?format=libsvm#" + str(Path(directory) / "cache"))
        external_model = xgb.train({"objective": "binary:logistic", "max_depth": 1,
                                    "tree_method": "hist", "nthread": 1, "seed": 0},
                                   external, num_boost_round=2)
        _require(external.num_row() == 4 and np.isfinite(external_model.predict(external)).all(),
                 "XGBoost external-memory mmap compatibility failed")
        del external_model, external
    key = Ed25519PrivateKey.generate()
    message = b"isolated-native-library-compatibility"
    key.public_key().verify(key.sign(message), message)
    context = ssl.create_default_context()
    _require(context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname, "default TLS verification changed")
    _require(callable(redis.Redis) and bool(psycopg2.__version__), "broker/ledger client imports failed")

    with tempfile.TemporaryDirectory(prefix="nija-sqlite-compat-") as directory:
        path = Path(directory) / "synthetic.db"
        with sqlite3.connect(path) as db:
            _require(db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal", "SQLite WAL unavailable")
            db.execute("CREATE TABLE pending_intents (order_id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("INSERT INTO pending_intents VALUES (?, ?)", ("synthetic-order", "pending"))
            # CVE-2026-119373: authentic upstream negative-rowid prefix case,
            # executed through the final interpreter's actual installed library.
            db.execute("CREATE VIRTUAL TABLE fts_regression USING fts5(x, detail=none)")
            db.executemany("INSERT INTO fts_regression(rowid, x) VALUES (?, ?)",
                           [(index, "ab") for index in range(1, 56)] + [(-9223372036854775808, "abc")])
            _require(db.execute("SELECT count(*) FROM fts_regression('a*')").fetchone() == (56,),
                     "SQLite upstream FTS5 negative-rowid regression failed")
        with sqlite3.connect(path) as reopened:
            _require(reopened.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite integrity failed")
            _require(reopened.execute("SELECT state FROM pending_intents WHERE order_id = ?",
                                      ("synthetic-order",)).fetchone() == ("pending",), "SQLite reopening lost data")
            try:
                reopened.execute("INSERT INTO pending_intents VALUES (?, ?)", ("synthetic-order", "duplicate"))
            except sqlite3.IntegrityError:
                pass
            else:
                raise RuntimeError("SQLite duplicate-key constraint failed")
    return {
        "scope": "isolated native-library, identity, TLS and synthetic SQLite compatibility",
        "python": sys.version,
        "openssl": ssl.OPENSSL_VERSION,
        "python_openssl_version_info": ssl.OPENSSL_VERSION_INFO,
        "openssl_apk_versions": openssl_apk_versions,
        "python_ssl_extension": str(Path(_ssl.__file__).resolve()),
        "python_ssl_linkage": python_ssl_linkage,
        "cryptography_openssl": crypto_openssl,
        "both_openssl_implementations_checked": True,
        "cryptography_extension_sha256": crypto_digest,
        "psycopg_extension_sha256": psycopg_digest,
        "libpq_compiled_version": libpq_compiled,
        "libpq_runtime_version": libpq_runtime,
        "libpq_offline_parser": "passed; no connection attempted",
        "sqlite": sqlite3.sqlite_version,
        "sqlite_source_id": sqlite_source_id,
        "sqlite_compile_options": sqlite_options,
        "sqlite_apk_version": "3.54.1-r100",
        "sqlite_package_sha256": sqlite_package["package_sha256"],
        "native_library_sha256": native_libraries,
        "runtime_pin_count": len(pins),
        "setuptools_builder": setuptools_builder,
        "runtime_setuptools_absent": True,
        "pip_installer": pip_installer,
        "requirements_sha256": hashlib.sha256(Path("/app/requirements.txt").read_bytes()).hexdigest(),
        "native_model_tests": "passed with synthetic arrays; no strategy or exchange invoked",
        "xgboost_library_sha256": xgboost_digest,
        "xgboost_backport_sha256": XGBOOST_DERIVED_SHA256,
        "xgboost_external_memory_mmap": "passed using temporary synthetic file-backed data",
        "sqlite_reopen_and_unique_constraint": "passed using temporary synthetic data",
        "live_orders_enabled": False,
        "production_observations_certified": False,
        "vulnerability_gates_evaluated": False,
    }


def main() -> None:
    """Run only the explicitly requested offline build or runtime verification."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("build", "runtime", "startup-probe", "source-constraints",
                                        "build-constraints", "cryptography-library", "psycopg-library",
                                        "xgboost-source", "pip-bootstrap", "normal-site"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.mode == "build":
        verify_build()
    elif args.mode == "normal-site":
        print(json.dumps(verify_normal_site_imports(), indent=2))
    elif args.mode == "pip-bootstrap":
        print(json.dumps(installed_pip_bootstrap(), indent=2))
    elif args.mode == "cryptography-library":
        print(cryptography_library())
    elif args.mode == "psycopg-library":
        print(psycopg_library())
    elif args.mode in ("startup-probe", "source-constraints", "build-constraints", "xgboost-source"):
        if args.output is None:
            parser.error(args.mode + " needs --output")
        if args.mode == "startup-probe":
            prepare_startup_probe(args.output)
        elif args.mode == "source-constraints":
            write_source_constraints(args.output)
        elif args.mode == "xgboost-source":
            prepare_xgboost_source(args.output)
        else:
            write_build_constraints(args.output)
    else:
        print(json.dumps(verify_runtime(), indent=2))


if __name__ == "__main__":
    main()
