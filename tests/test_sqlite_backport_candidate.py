"""Synthetic rejection fixtures, never production or independent review evidence."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("sqlite_backport_candidate", ROOT / "scripts/sqlite_backport_candidate.py")
candidate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(candidate)


def _tar_member(name: str, value: bytes, *, link_target: str | None = None) -> bytes:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        member = tarfile.TarInfo(name)
        if link_target is None:
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
        else:
            member.type = tarfile.SYMTYPE
            member.linkname = link_target
            archive.addfile(member)
    return stream.getvalue()


class OriginalSourceTests(unittest.TestCase):
    """Reject changed bytes, destinations and upstream recipe structure."""

    def test_rejects_unreviewed_hosts_before_connecting(self) -> None:
        with patch.object(candidate.urllib.request, "build_opener") as opener:
            for url in ("http://www.sqlite.org/2026/sqlite-src-3540100.zip",
                        "https://www.sqlite.org/2026/sqlite-src-3540100.zip?other=1",
                        "https://example.invalid/APKBUILD", candidate.RECIPE_URL + "/extra"):
                with self.subTest(url=url), self.assertRaises(RuntimeError):
                    candidate.download_original(url)
            opener.assert_not_called()

    def test_exact_https_source_has_timeout_and_size_bound(self) -> None:
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.read.return_value = b"synthetic-source"
        with patch.object(candidate.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(candidate.download_original(candidate.RECIPE_URL), b"synthetic-source")
        self.assertEqual(opener.open.call_args.kwargs, {"timeout": 30})
        self.assertEqual(opener.open.call_args.args[0].full_url, candidate.RECIPE_URL)
        self.assertEqual(opener.open.call_args.args[0].get_method(), "GET")
        response.read.assert_called_once_with(candidate.MAX_DOWNLOAD_BYTES + 1)
        opener.open.return_value.__exit__.assert_called_once()

    def test_redirects_errors_and_oversized_downloads_are_not_followed(self) -> None:
        processor = candidate._ExactHTTP200()
        for status in (301, 302, 303, 307, 308, 500):
            response = MagicMock(code=status)
            with self.subTest(status=status), self.assertRaises(RuntimeError):
                processor.https_response(MagicMock(), response)
            response.close.assert_called_once()
        for content in (b"", b"x" * (candidate.MAX_DOWNLOAD_BYTES + 1)):
            opener = MagicMock()
            opener.open.return_value.__enter__.return_value.read.return_value = content
            with self.subTest(size=len(content)):
                with patch.object(candidate.urllib.request, "build_opener", return_value=opener):
                    with self.assertRaises(RuntimeError):
                        candidate.download_original(candidate.RECIPE_URL)
                self.assertEqual(opener.open.call_count, 1)
                opener.open.return_value.__exit__.assert_called_once()

    def test_checks_all_three_independent_archive_hash_algorithms(self) -> None:
        source = b"synthetic-checksum-test"
        expected = {"url": "https://example.invalid/synthetic", "size": len(source),
                    **{name: hashlib.new(name, source).hexdigest() for name in ("sha256", "sha3_256", "sha512")}}
        self.assertEqual(candidate.verify_source(source, expected), expected)
        for field in ("size", "sha256", "sha3_256", "sha512"):
            changed = copy.deepcopy(expected)
            changed[field] = 0 if field == "size" else "0" * len(changed[field])
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                candidate.verify_source(source, changed)

    def test_unauthenticated_recipe_never_reaches_rewrite(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            candidate.experimental_recipe(b"pkgname=sqlite\npkgver=3.54.1\npkgrel=0\n")

    def test_recipe_rewrite_preserves_functional_build_and_source_checksums(self) -> None:
        # Authenticate this explicit synthetic fixture only for this unit test.
        source = (b'maintainer="Jingyun Hua <huajingyun@loongson.cn>"\n'
                  b'pkgname=sqlite\npkgver=3.54.1\npkgrel=0\n'
                  b'pkgdesc="C library that implements an SQL database engine"\n'
                  b'options="!check"\nbuild() { make; }\nsha512sums="synthetic"\n')
        with patch.object(candidate, "RECIPE_SHA256", hashlib.sha256(source).hexdigest()):
            result = candidate.experimental_recipe(source)
        self.assertIn(b"pkgrel=100\n", result)
        self.assertIn(b'maintainer="Jingyun Hua <huajingyun@loongson.cn>"\n', result)
        self.assertEqual(result.split(b'options="!check"', 1)[1], source.split(b'options="!check"', 1)[1])
        for original in (b"pkgrel=0\n", b'pkgdesc="C library that implements an SQL database engine"\n'):
            duplicate = source + original
            with patch.object(candidate, "RECIPE_SHA256", hashlib.sha256(duplicate).hexdigest()):
                with self.assertRaises(RuntimeError):
                    candidate.experimental_recipe(duplicate)

    def test_source_acquisition_refuses_reusing_an_existing_evidence_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(candidate, "download_original") as download:
                with self.assertRaises(FileExistsError):
                    candidate.acquire_sources(Path(directory))
                download.assert_not_called()


class PackageMetadataTests(unittest.TestCase):
    """Test parsing only; real signature validation is done by apk, never mocked here."""

    def setUp(self) -> None:
        self.metadata = ("pkgname = sqlite-libs\npkgver = 3.54.1-r100\norigin = sqlite\narch = x86_64\n"
                         "packager = " + candidate.PACKAGER + "\n").encode()
        self.signature_name = ".SIGN.RSA256.nija-sqlite-ci.rsa.pub"
        self.library = b"synthetic-shared-library-bytes"

    def package_bytes(self, metadata: bytes | None = None, signature_name: str | None = None,
                      signature_size: int = 512, *, link_target: str = "libsqlite3.so.3.54.1",
                      payload: bytes | None = None) -> bytes:
        if payload is None:
            payload = (_tar_member("usr/lib/libsqlite3.so.0", b"", link_target=link_target)
                       + _tar_member("usr/lib/libsqlite3.so.3.54.1", self.library))
        return (_tar_member(signature_name or self.signature_name, b"s" * signature_size)
                + _tar_member(".PKGINFO", metadata if metadata is not None else self.metadata)
                + payload)

    def inspect(self, content: bytes) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sqlite-libs-3.54.1-r100.apk"
            path.write_bytes(content)
            return candidate.inspect_signed_package(path)

    def test_concatenated_apk_streams_bind_metadata_signature_name_and_library(self) -> None:
        result = self.inspect(self.package_bytes())
        self.assertEqual(result["pkginfo"]["pkgver"], [candidate.APK_VERSION])
        self.assertEqual(result["signature_members"], [self.signature_name])
        self.assertEqual(result["library_sha256"],
                         {"usr/lib/libsqlite3.so.3.54.1": hashlib.sha256(self.library).hexdigest()})
        self.assertEqual(result["payload_files"], ["usr/lib/libsqlite3.so.0", "usr/lib/libsqlite3.so.3.54.1"])
        self.assertFalse(result["vendor_binary"])
        self.assertFalse(result["independent_certification"])

    def test_requires_the_packaged_soname_link_to_match_the_pinned_library(self) -> None:
        for target in ("libsqlite3.so.0.8.6", "libsqlite3.so"):
            with self.subTest(target=target), self.assertRaises(RuntimeError):
                self.inspect(self.package_bytes(link_target=target))

    def test_rejects_wrong_signature_scheme_size_or_duplicate(self) -> None:
        for data in (self.package_bytes(signature_name=".SIGN.RSA.other.pub"),
                     self.package_bytes(signature_size=256),
                     self.package_bytes() + _tar_member(self.signature_name, b"s" * 512)):
            with self.subTest(size=len(data)), self.assertRaises(RuntimeError):
                self.inspect(data)

    def test_rejects_vendor_identity_claim_or_incorrect_version_origin_and_arch(self) -> None:
        for before, after in ((b"3.54.1-r100", b"3.53.4-r0"), (b"origin = sqlite", b"origin = other"),
                              (b"arch = x86_64", b"arch = aarch64"),
                              (candidate.PACKAGER.encode(), b"Alpine vendor")):
            with self.subTest(before=before), self.assertRaises(RuntimeError):
                self.inspect(self.package_bytes(metadata=self.metadata.replace(before, after)))

    def test_rejects_duplicate_metadata_and_library_inventory(self) -> None:
        for extra in (_tar_member(".PKGINFO", self.metadata),
                      _tar_member("usr/lib/libsqlite3.so.3.54.1", self.library),
                      _tar_member("usr/lib/libsqlite3.so.0", b"", link_target="libsqlite3.so.3.54.1"),
                      _tar_member("usr/lib/libsqlite3.so.other", self.library),
                      _tar_member("usr/bin/sqlite3", b"unreviewed shell")):
            with self.subTest(extra_size=len(extra)), self.assertRaises(RuntimeError):
                self.inspect(self.package_bytes() + extra)

    def test_rejects_missing_or_misdirected_library_links_and_unexpected_payload_types(self) -> None:
        library = _tar_member("usr/lib/libsqlite3.so.3.54.1", self.library)
        link = _tar_member("usr/lib/libsqlite3.so.0", b"", link_target="libsqlite3.so.3.54.1")
        payloads = (
            library,
            link,
            _tar_member("usr/lib/libsqlite3.so.0.8.6", self.library) + link,
            _tar_member("usr/lib/extra/libsqlite3.so.3.54.1", self.library) + link,
            _tar_member("usr/lib/libsqlite3.so.3.54.1", b"", link_target="../../bin/sqlite3") + link,
            library + _tar_member("usr/lib/libsqlite3.so.0", self.library),
            library + _tar_member("usr/lib/libsqlite3.so.0", b"", link_target="../../bin/sqlite3"),
            library + _tar_member("usr/lib/libsqlite3.so.0", b"", link_target="/usr/lib/libsqlite3.so.3.54.1"),
        )
        for index, payload in enumerate(payloads):
            with self.subTest(case=index), self.assertRaises(RuntimeError):
                self.inspect(self.package_bytes(payload=payload))


if __name__ == "__main__":
    unittest.main()
