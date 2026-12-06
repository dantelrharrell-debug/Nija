"""The VEX image binding is valid only for the exact image, package and library."""

import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import validate_vex_image_binding as vb  # noqa: E402

IMAGE = "sha256:" + "a" * 64
LIBRARY = b"\x7fELF synthetic sqlite library bytes"
APK_DB = "P:musl\nV:1.2.5-r10\nA:x86_64\n\nP:sqlite-libs\nV:3.54.1-r100\nA:x86_64\n\n"


def _vex(digest=IMAGE, version="3.54.1-r100"):
    return {"statements": [{
        "vulnerability": {"name": "CVE-2026-119586"}, "status": "not_affected",
        "justification": "vulnerable_code_not_present",
        "products": [{"@id": f"pkg:oci/nija-candidate@{digest.replace(':', '%3A')}?arch=amd64",
                      "subcomponents": [{"@id": f"pkg:apk/alpine/sqlite-libs@{version}?arch=x86_64"}]}],
    }]}


def _package(library=LIBRARY):
    return {"pkginfo": {"pkgname": ["sqlite-libs"], "origin": ["sqlite"],
                        "pkgver": ["3.54.1-r100"], "arch": ["x86_64"]},
            "library_sha256": {"usr/lib/libsqlite3.so.3.54.1": hashlib.sha256(library).hexdigest()}}


def _rootfs(library=LIBRARY, apk_db=APK_DB, extra=()):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in (("lib/apk/db/installed", apk_db.encode()),
                           ("usr/lib/libsqlite3.so.3.54.1", library), *extra):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    buffer.seek(0)
    return buffer


def _run(vex=None, package=None, rootfs=None, image=IMAGE):
    facts = vb.inspect(rootfs or _rootfs(), "libsqlite3.so.3.54.1")
    return vb.validate(vex or _vex(), image, package or _package(), facts)


def test_exact_image_package_and_library_bind():
    result = _run()
    assert result["binding_valid"] is True and all(result["checks"].values())
    assert result["applies_or_waives_anything"] is False


@pytest.mark.parametrize("kwargs,failed", [
    ({"image": "sha256:" + "b" * 64}, "product_digest_matches_scanned_image"),
    ({"rootfs": _rootfs(apk_db=APK_DB.replace("3.54.1-r100", "3.54.1-r101"))},
     "installed_sqlite_libs_matches_subcomponent"),
    ({"rootfs": _rootfs(library=LIBRARY + b"x")}, "installed_library_matches_reviewed_package"),
    ({"rootfs": _rootfs(extra=(("usr/bin/sqlite3", b"cli"),))}, "no_sqlite3_cli_entry"),
    ({"rootfs": _rootfs(library=LIBRARY + b"sqlite3_recover"),
      "package": _package(LIBRARY + b"sqlite3_recover")}, "no_recover_code_in_library"),
])
def test_any_mismatch_invalidates_binding(kwargs, failed):
    result = _run(**kwargs)
    assert result["binding_valid"] is False
    assert result["checks"][failed] is False


@pytest.mark.parametrize("vex", [
    {"statements": []},
    {"statements": [dict(_vex()["statements"][0], products=[{"@id": "pkg:apk/alpine/sqlite-libs"}])]},
    _vex(version="3.54.1-r100?arch=aarch64"),
])
def test_unbound_or_broad_vex_is_rejected(vex):
    with pytest.raises(ValueError):
        _run(vex=vex)


def test_cli_fails_closed_on_missing_input(tmp_path):
    vex = tmp_path / "vex.json"
    vex.write_text(json.dumps(_vex()))
    out = tmp_path / "out.json"
    code = vb.main(["--vex", str(vex), "--image-id", IMAGE, "--package-verification",
                    str(tmp_path / "missing.json"), "--rootfs-tar", str(tmp_path / "missing.tar"),
                    "--output", str(out)])
    assert code == 1 and json.loads(out.read_text())["binding_valid"] is False


def test_repository_vex_does_not_bind_a_different_image(tmp_path):
    vex = json.loads((ROOT / "docs/security/vex/CVE-2026-119586.openvex.json").read_text())
    digest, version, arch = vb._vex_binding(vex)
    assert digest.startswith("sha256:") and version == "3.54.1-r100" and arch == "x86_64"
    assert _run(vex=vex)["checks"]["product_digest_matches_scanned_image"] is False


@pytest.mark.parametrize("apk_db", [
    APK_DB + APK_DB.split("\n\n")[1] + "\n",
    APK_DB.replace("P:sqlite-libs\n", "P:sqlite-libs\nA:x86_64\n"),
])
def test_ambiguous_installed_package_metadata_is_not_evidence(apk_db):
    result = _run(rootfs=_rootfs(apk_db=apk_db))
    assert result["binding_valid"] is False
    assert result["checks"]["installed_sqlite_libs_matches_subcomponent"] is False


@pytest.mark.parametrize("path,data", [
    ("./lib/apk/db/installed", APK_DB.encode()),
    ("./usr/lib/libsqlite3.so.3.54.1", LIBRARY),
])
def test_ambiguous_archive_members_are_not_evidence(path, data):
    with pytest.raises(ValueError, match="ambiguous_rootfs_member"):
        _run(rootfs=_rootfs(extra=((path, data),)))


@pytest.mark.parametrize("field", ["arch", "pkgname", "origin"])
def test_package_evidence_requires_the_reviewed_package_identity(field):
    package = _package()
    package["pkginfo"].pop(field)
    assert _run(package=package)["checks"]["package_verification_matches_subcomponent"] is False


def test_cli_reports_malformed_document_without_echoing_contents(tmp_path):
    vex, package, rootfs, out = (tmp_path / name for name in ("vex", "package", "rootfs", "out"))
    vex.write_text(json.dumps({"statements": [None]}))
    package.write_text(json.dumps(_package()))
    rootfs.write_bytes(_rootfs().getvalue())
    code = vb.main(["--vex", str(vex), "--image-id", IMAGE, "--package-verification",
                    str(package), "--rootfs-tar", str(rootfs), "--output", str(out)])
    assert code == 1 and json.loads(out.read_text())["binding_valid"] is False


@pytest.mark.parametrize("library_path, expected", [
    ("usr/lib/libsqlite3.so.3.54.1", True),
    ("opt/libsqlite3.so.3.54.1", False),
])
def test_cli_requires_the_package_evidence_to_name_the_installed_library(tmp_path, library_path, expected):
    vex, package, rootfs, out = (tmp_path / name for name in ("vex", "package", "rootfs", "out"))
    vex.write_text(json.dumps(_vex()))
    record = _package()
    record["library_sha256"] = {library_path: hashlib.sha256(LIBRARY).hexdigest()}
    package.write_text(json.dumps(record))
    rootfs.write_bytes(_rootfs().getvalue())
    code = vb.main(["--vex", str(vex), "--image-id", IMAGE, "--package-verification",
                    str(package), "--rootfs-tar", str(rootfs), "--output", str(out)])
    result = json.loads(out.read_text())
    assert code == (0 if expected else 1)
    assert result["binding_valid"] is expected
    assert result["applies_or_waives_anything"] is False
