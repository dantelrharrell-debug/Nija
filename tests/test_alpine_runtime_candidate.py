"""Reject candidate recipe drift and tampered dependency acquisition evidence."""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shlex
import stat
# Required for executable shell and filesystem regression tests reviewed below.
import subprocess  # nosec B404
import tarfile
import tempfile
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prepare = _load("prepare_alpine_runtime_candidate")
check = _load("alpine_runtime_candidate_checks")


class AlpineRecipeTests(unittest.TestCase):
    """The experiment must retain canonical execution and exact runtime pins."""

    def setUp(self) -> None:
        self.source = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    def test_preserves_source_patchers_guards_and_canonical_entrypoint(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        original_tail = self.source.split("COPY scripts/ scripts/", 1)[1]
        candidate_tail = candidate.split("COPY scripts/ scripts/", 1)[1]
        expected_tail = original_tail.replace(
            prepare._HOME_SETUP,
            "    test \"$(getent passwd nija | cut -d: -f6-7)\" = '/home/nija:/bin/bash' && \\\n",
        )
        expected_tail = expected_tail.replace(
            "RUN install -d -m 0700 -o nija -g nija /home/nija /home/nija/.ssh && \\\n",
            "RUN (install -d -m 0700 -o nija -g nija /home/nija /home/nija/.ssh "
            "|| { echo 'candidate_runtime: directory_install_failed' >&2; exit 1; }) && \\\n"
            "    (chmod 'u=rwx,go=,a-s,a-t' /home/nija /home/nija/.ssh "
            "|| { echo 'candidate_runtime: directory_mode_failed' >&2; exit 1; }) && \\\n",
            1,
        )
        for assertion, label in (
            ("test \"$(getent passwd nija | cut -d: -f6-7)\" = '/home/nija:/bin/bash'", "account_home_shell"),
            ("test -x /bin/bash", "bash_executable"),
            ("test \"$(stat -c '%a' /home/nija/.ssh)\" = '700'", "ssh_mode"),
        ):
            expected_tail = expected_tail.replace(
                assertion,
                "(" + assertion + " || { echo 'candidate_runtime: " + label
                + "_failed' >&2; exit 1; })",
                1,
            )
        self.assertEqual(candidate_tail, expected_tail)
        self.assertIn("ARG PYTHON_BASE=" + prepare.PYTHON_BASE, candidate)
        self.assertEqual(candidate.count("        if pip install "), 1)
        self.assertIn("--report /opt/nija-pip-install.json -r requirements.txt", candidate)
        self.assertIn("-r requirements.txt -c /opt/nija-source-constraints.txt", candidate)
        self.assertLess(candidate.index("source-constraints "), candidate.index("        if pip install "))
        self.assertNotIn("COPY --from=alpine-dependencies /opt/nija-build-tools ", candidate)
        self.assertIn("--require-hashes", candidate)

    def test_refuses_changed_install_or_account_boundary(self) -> None:
        for original, changed in (
            (prepare._USER_SETUP, prepare._USER_SETUP + " --unexpected-option"),
            ("--report /opt/nija-pip-install.json", "--report /opt/other-report.json"),
            ("COPY scripts/ scripts/", "COPY scripts scripts"),
        ):
            with self.subTest(original=original):
                source = self.source.replace(original, changed, 1)
                with self.assertRaises(ValueError):
                    prepare.prepare_candidate(source)

    def test_runtime_dependency_copy_replaces_stale_code_and_metadata(self) -> None:
        """Reproduce directory-overlay leftovers and execute the candidate cleanup."""
        import shutil

        candidate = prepare.prepare_candidate(self.source)
        runtime = candidate.split("\nFROM ${PYTHON_BASE}\n", 1)[1]
        site_packages = "/usr/local/lib/python3.11/site-packages"
        copy_instruction = "COPY --from=alpine-dependencies " + site_packages + " " + site_packages
        instructions = runtime.splitlines()
        self.assertEqual(instructions.count(copy_instruction), 1)
        cleanup = instructions[instructions.index(copy_instruction) - 1]
        self.assertEqual(cleanup, "RUN rm -rf -- " + site_packages)
        self.assertEqual(candidate.count(cleanup), 1)
        base_files = {
            "pip/__init__.py": b"base pip",
            "pip-24.0.dist-info/METADATA": b"Version: 24.0\n",
            "pip/_vendor/wheel/legacy_only.py": b"stale vendored code",
            "pip/_vendor/wheel-0.45.1.dist-info/METADATA": b"Version: 0.45.1\n",
            "setuptools-79.0.1.dist-info/METADATA": b"Version: 79.0.1\n",
            "setuptools/_vendor/jaraco/context_legacy.py": b"stale vendored code",
            "setuptools/_vendor/jaraco.context-5.3.0.dist-info/METADATA": b"Version: 5.3.0\n",
            "base-only.pth": b"stale base hook",
        }
        builder_files = {
            "pip/__init__.py": b"builder pip",
            "pip-26.3.dist-info/METADATA": b"Version: 26.3\n",
            "pip/_vendor/wheel/util.py": b"verified builder vendor",
            "setuptools/__init__.py": b"builder setuptools",
            "setuptools-84.1.0.dist-info/METADATA": b"Version: 84.1.0\n",
            "setuptools/_vendor/jaraco/context.py": b"verified builder vendor",
            ".builder-marker": b"complete builder tree includes hidden files",
        }
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            builder = fixture / "builder" / "site-packages"
            destination = fixture / "runtime" / "site-packages"
            for tree, contents in ((builder, builder_files), (destination, base_files)):
                for name, data in contents.items():
                    path = tree / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            outside = destination.parent / "stdlib-sentinel.py"
            outside.write_bytes(b"preserve adjacent runtime files")
            # Docker COPY merges directories and overwrites matching files;
            # an overlay alone leaves base-only code, metadata and hooks behind.
            shutil.copytree(builder, destination, dirs_exist_ok=True)
            overlay = {str(path.relative_to(destination)): path.read_bytes()
                       for path in destination.rglob("*") if path.is_file()}
            self.assertEqual(overlay, {**base_files, **builder_files})
            arguments = shlex.split(cleanup.removeprefix("RUN "))
            self.assertEqual(arguments, ["rm", "-rf", "--", site_packages])
            arguments[0], arguments[-1] = "/bin/rm", str(destination)
            # Execute the reviewed cleanup with a fixed rm executable; rebind
            # the package operand to a private disposable fixture.
            subprocess.run(  # nosec B603
                arguments, check=True, capture_output=True, timeout=5,
            )
            self.assertFalse(destination.exists())
            self.assertEqual(outside.read_bytes(), b"preserve adjacent runtime files")
            shutil.copytree(builder, destination)
            replaced = {str(path.relative_to(destination)): path.read_bytes()
                        for path in destination.rglob("*") if path.is_file()}
            self.assertEqual(replaced, builder_files)

    def test_runtime_shell_block_stops_at_each_failed_assertion(self) -> None:
        """Execute generated shell logic with disposable account/filesystem stand-ins."""
        candidate = prepare.prepare_candidate(self.source)
        runtime = candidate.split("\nFROM ${PYTHON_BASE}\n", 1)[1]
        command = runtime.split("\nUSER nija\n", 1)[0].rsplit("\nRUN ", 1)[1]
        # Shell builtins precede PATH commands. Override only the executable
        # probe for its failure case; delegate other tests to the real builtin.
        test_wrapper = """\
test() {
    if [ "$#" -eq 2 ] && [ "$1" = '-x' ] && [ "$2" = '/bin/bash' ]; then
        printf '%s\\n' bash >> "$NIJA_RUNTIME_TRACE"
        if [ "$NIJA_RUNTIME_FAILURE" = 'bash_executable' ]; then return 1; fi
    fi
    command test "$@"
}
"""
        stand_ins = {
            "install": """\
#!/bin/sh
[ "$*" = '-d -m 0700 -o nija -g nija /home/nija /home/nija/.ssh' ] || exit 90
printf '%s\\n' install >> "$NIJA_RUNTIME_TRACE"
[ "$NIJA_RUNTIME_FAILURE" != 'directory_install' ]
""",
            "chmod": """\
#!/bin/sh
[ "$*" = 'u=rwx,go=,a-s,a-t /home/nija /home/nija/.ssh' ] || exit 90
printf '%s\\n' chmod >> "$NIJA_RUNTIME_TRACE"
[ "$NIJA_RUNTIME_FAILURE" != 'directory_mode' ]
""",
            "getent": """\
#!/bin/sh
[ "$*" = 'passwd nija' ] || exit 90
printf '%s\\n' getent >> "$NIJA_RUNTIME_TRACE"
case "$NIJA_RUNTIME_FAILURE" in
    account_home) printf '%s\\n' 'nija:x:1000:100:fixture:/wrong:/bin/bash' ;;
    account_shell) printf '%s\\n' 'nija:x:1000:100:fixture:/home/nija:/bin/false' ;;
    account_missing) exit 2 ;;
    *) printf '%s\\n' 'nija:x:1000:100:fixture:/home/nija:/bin/bash' ;;
esac
""",
            "stat": """\
#!/bin/sh
[ "$*" = '-c %a /home/nija/.ssh' ] || exit 90
printf '%s\\n' stat >> "$NIJA_RUNTIME_TRACE"
if [ "$NIJA_RUNTIME_FAILURE" = 'ssh_mode' ]; then
    printf '%s\\n' 2700
else
    printf '%s\\n' 700
fi
""",
        }
        cases = (
            ("none", None, ["install", "chmod", "getent", "bash", "stat"]),
            ("directory_install", "directory_install", ["install"]),
            ("directory_mode", "directory_mode", ["install", "chmod"]),
            ("account_home", "account_home_shell", ["install", "chmod", "getent"]),
            ("account_shell", "account_home_shell", ["install", "chmod", "getent"]),
            ("account_missing", "account_home_shell", ["install", "chmod", "getent"]),
            ("bash_executable", "bash_executable", ["install", "chmod", "getent", "bash"]),
            ("ssh_mode", "ssh_mode", ["install", "chmod", "getent", "bash", "stat"]),
        )
        for failure, label, expected_trace in cases:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                fixture = Path(directory)
                trace = fixture / "trace"
                for name, script in stand_ins.items():
                    executable = fixture / name
                    executable.write_text(script, encoding="utf-8")
                    executable.chmod(0o700)
                # Execute repository-owned generated shell with fixed private
                # stand-ins and a restricted environment; no external input.
                result = subprocess.run(  # nosec B603
                    ["/bin/sh", "-c", test_wrapper + command],
                    cwd=fixture,
                    env={"PATH": str(fixture) + ":/usr/bin:/bin", "HOME": directory,
                         "NIJA_RUNTIME_FAILURE": failure, "NIJA_RUNTIME_TRACE": str(trace)},
                    capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(trace.read_text(encoding="utf-8").splitlines(), expected_trace)
                self.assertEqual(result.stdout, "")
                if label is None:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stderr, "")
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stderr, "candidate_runtime: " + label + "_failed\n")

    def test_real_directory_mode_normalization_clears_inherited_setgid(self) -> None:
        """Reproduce GNU install's preserved SGID bit using disposable directories."""
        candidate = prepare.prepare_candidate(self.source)
        normalization = candidate.split("    (chmod ", 1)[1].split(" ||", 1)[0]
        mode, *paths = shlex.split(normalization)
        self.assertEqual(paths, ["/home/nija", "/home/nija/.ssh"])
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "synthetic-home"
            ssh = home / ".ssh"
            home.mkdir(mode=0o755)
            home.chmod(0o2755)
            # Fixed absolute executable and arguments target disposable paths.
            subprocess.run(  # nosec B603
                ["/usr/bin/install", "-d", "-m", "0700", str(home), str(ssh)],
                check=True, capture_output=True, timeout=5,
            )
            self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in (home, ssh)], [0o2700, 0o2700])
            # Fixed absolute executable uses the reviewed fixture's mode and
            # disposable paths to verify that inherited special bits are cleared.
            subprocess.run(  # nosec B603
                ["/bin/chmod", mode, str(home), str(ssh)],
                check=True, capture_output=True, timeout=5,
            )
            self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in (home, ssh)], [0o700, 0o700])

    def test_refuses_duplicate_or_altered_runtime_shell_block(self) -> None:
        """Inline diagnostics must retain the complete reviewed runtime boundary."""
        block = self.source.split("\nUSER nija\n", 1)[0].rsplit("\nRUN ", 1)[1]
        changes = (
            self.source + "\nRUN " + block + "\n",
            self.source.replace("-m 0700 -o nija", "-m 0755 -o nija", 1),
            self.source.replace("test -x /bin/bash", "test -e /bin/bash", 1),
            self.source.replace("/home/nija/.ssh)\" = '700'", "/home/nija/.ssh)\" = '755'", 1),
        )
        for source in changes:
            with self.subTest(source=source[-650:]):
                self.assertNotEqual(source, self.source)
                with self.assertRaises(ValueError):
                    prepare.prepare_candidate(source)

    def test_metadata_stage_provides_its_own_bash_interpreter(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        metadata = candidate.split("FROM ${PYTHON_BASE} AS release-metadata\n", 1)[1]
        metadata = metadata.split("\nFROM ${PYTHON_BASE}\n", 1)[0]
        self.assertIn("apk --cache-dir /tmp/nija-apk-cache add bash git;", metadata)
        self.assertIn("RUN ./inject_git_metadata.sh", metadata)
        self.assertLess(metadata.index("add bash git;"), metadata.index("RUN ./inject_git_metadata.sh"))

    def test_ci_verifier_uses_explicit_support_context(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        self.assertNotIn("COPY scripts/alpine_runtime_candidate_checks.py", candidate)
        self.assertIn("COPY --from=nija-candidate-support /alpine_runtime_candidate_checks.py", candidate)
        self.assertIn(
            "COPY --from=alpine-dependencies /opt/alpine_runtime_candidate_checks.py "
            "/app/scripts/alpine_runtime_candidate_checks.py", candidate,
        )
        workflow = (ROOT / ".github/workflows/kraken-alpine-runtime-candidate.yml").read_text()
        self.assertIn('--build-context "nija-candidate-support=$RUNNER_TEMP/nija-alpine-support"', workflow)
        self.assertIn('mkdir "$RUNNER_TEMP/nija-alpine-support"', workflow)
        self.assertIn('for helper in alpine_runtime_candidate_checks.py sqlite_backport_candidate.py;', workflow)
        self.assertIn('test ! -L "scripts/$helper"', workflow)
        self.assertIn('cp "scripts/$helper" "$RUNNER_TEMP/nija-alpine-support/"', workflow)
        self.assertIn('[[ "$support_count" -eq 2 ]]', workflow)
        self.assertIn("scripts/*", (ROOT / ".dockerignore").read_text())
        self.assertNotIn("!scripts/alpine_runtime_candidate_checks.py", (ROOT / ".dockerignore").read_text())

    def test_candidate_refreshes_vulnerable_setuptools_vendor_bundle(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        self.assertIn("setuptools-84.2.1-py3-none-any.whl", candidate)
        self.assertIn("ca140b45d5325a9478f880e351484f62fef15f336462e449ca0c03c873d589c2", candidate)
        self.assertIn("--no-deps --force-reinstall", candidate)
        self.assertIn("/opt/nija-setuptools-security-upgrade.json", candidate)
        self.assertIn("RUNTIME_PIN_OVERRIDES", (ROOT / "scripts/alpine_runtime_candidate_checks.py").read_text())

    def test_sqlite_shell_vex_is_exact_and_backed_by_package_boundary(self) -> None:
        vex = json.loads((ROOT / "scripts/alpine_runtime_candidate_vex.json").read_text())
        self.assertEqual(len(vex["statements"]), 1)
        statement = vex["statements"][0]
        self.assertEqual(statement["vulnerability"]["name"], "CVE-2026-119586")
        self.assertEqual(statement["status"], "not_affected")
        self.assertEqual(statement["justification"], "vulnerable_code_not_present")
        self.assertEqual(
            statement["products"][0]["identifiers"]["purl"],
            "pkg:apk/alpine/sqlite-libs@3.54.1-r100?arch=x86_64&distro=alpine-3.24.4&upstream=sqlite",
        )
        self.assertIn("sqlite3 executable", statement["impact_statement"])
        workflow = (ROOT / ".github/workflows/kraken-alpine-runtime-candidate.yml").read_text()
        self.assertIn("vex: scripts/alpine_runtime_candidate_vex.json", workflow)

    def test_private_signer_is_mounted_only_after_compilation_and_regressions(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        sqlite_stage = candidate.split("FROM ${PYTHON_BASE} AS sqlite-backport-builder\n", 1)[1]
        sqlite_stage = sqlite_stage.split("FROM ${PYTHON_BASE} AS alpine-dependencies\n", 1)[0]
        self.assertEqual(sqlite_stage.count("--mount=type=secret"), 1)
        self.assertLess(sqlite_stage.index("make -j2 testfixture"), sqlite_stage.index("--mount=type=secret"))
        self.assertLess(sqlite_stage.index("sessioncorrupt.test"), sqlite_stage.index("--mount=type=secret"))
        self.assertNotIn("ENV PACKAGER_PRIVKEY", candidate)
        self.assertNotIn("COPY /run/secrets", candidate)
        self.assertIn("sigtype=RSA256", candidate)
        self.assertIn("ABUILD_CONF=/dev/null ABUILD_USERCONF=/dev/null", candidate)
        self.assertIn("apk --no-network --keys-dir /tmp/nija-sqlite-trust add", candidate)
        self.assertNotIn("--allow-untrusted", candidate)
        self.assertIn("cp /lib/apk/db/installed /opt/nija-runtime-apk-evidence/installed-db", candidate)
        workflow = (ROOT / ".github/workflows/kraken-alpine-runtime-candidate.yml").read_text()
        self.assertIn('signer_directory="$RUNNER_TEMP/nija-sqlite-ci-private"', workflow)
        self.assertIn('--secret "id=nija-sqlite-ci-key,src=$signer_file"', workflow)
        self.assertIn('trap \'rm -f "$signer_file"; rmdir "$signer_directory"\' EXIT', workflow)

    def test_sqlite_index_receives_its_isolated_public_key_before_verification(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        signing = candidate.split("RUN --mount=type=secret,id=nija-sqlite-ci-key,", 1)[1]
        signing = signing.split("\nRUN python -I -S /opt/sqlite_backport_candidate.py package", 1)[0]
        keyring = "mkdir -m 700 /tmp/nija-sqlite-trust;"
        public_key = "cp /opt/nija-sqlite-backport/nija-sqlite-ci.rsa.pub /tmp/nija-sqlite-trust/;"
        invocation = "APK='apk --no-network --keys-dir /tmp/nija-sqlite-trust'"
        self.assertLess(signing.index(keyring), signing.index(public_key))
        self.assertLess(signing.index(public_key), signing.index(invocation))
        self.assertLess(signing.index(invocation), signing.index("rootpkg index"))
        self.assertIn("apk --no-network --keys-dir /tmp/nija-sqlite-trust verify", signing)
        self.assertIn("trap 'rm -rf /tmp/nija-sqlite-trust' EXIT;", signing)
        self.assertEqual(signing.count("APK="), 1)
        self.assertNotIn("cp /etc/apk/keys", signing)
        self.assertNotIn(" /etc/apk/keys/", signing)
        self.assertNotIn("--allow-untrusted", signing)

    def test_sqlite_index_keyring_override_does_not_escape_the_signing_command(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        self.assertNotIn("ENV APK=", candidate)
        self.assertNotIn("export APK=", candidate)
        self.assertIn("APK='apk --no-network --keys-dir /tmp/nija-sqlite-trust' \\\n"
                      "      abuild -F -K", candidate)
        builder = candidate.split("FROM ${PYTHON_BASE} AS alpine-dependencies\n", 1)[1]
        self.assertNotIn("APK=", builder)
        self.assertNotIn("COPY --from=sqlite-backport-builder /tmp/nija-sqlite-trust", candidate)

    def test_native_crypto_build_keeps_backend_pins_separate_from_runtime(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        self.assertIn("--build-constraint /opt/nija-build-constraints.txt", candidate)
        self.assertIn("OPENSSL_DIR=/usr OPENSSL_NO_VENDOR=1 OPENSSL_STATIC=0", candidate)
        self.assertIn('MATURIN_PEP517_ARGS="--compatibility linux"', candidate)
        self.assertIn("MATURIN_NO_INSTALL_RUST=1", candidate)
        self.assertIn("cargo=1.96.1-r0 libffi-dev openssl-dev pkgconf", candidate)
        self.assertIn('readelf -d "$crypto_library"', candidate)
        runtime = candidate.split("\nFROM ${PYTHON_BASE}\n", 1)[1]
        self.assertNotIn(" add cargo", runtime)
        self.assertNotIn(" add abuild", runtime)
        self.assertNotIn("COPY --from=sqlite-backport-builder /work", runtime)

    def test_postgres_headers_are_build_only_and_runtime_libpq_is_signed(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        builder = candidate.split("FROM ${PYTHON_BASE} AS alpine-dependencies\n", 1)[1]
        builder = builder.split("FROM ${PYTHON_BASE} AS release-metadata\n", 1)[0]
        runtime = candidate.split("\nFROM ${PYTHON_BASE}\n", 1)[1]
        self.assertIn("libpq-dev=18.7-r0", builder)
        self.assertIn("pg_config --version", builder)
        self.assertIn("libpq=18.7-r0", runtime)
        self.assertNotIn("libpq-dev", runtime)
        self.assertIn("Shared library: [libpq.so.5]", builder)
        self.assertIn("readelf -d /usr/lib/libpq.so.5", builder)

    def test_musl_mmap_probe_runs_before_unchanged_dependency_retries(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        self.assertLess(candidate.index("xgboost-source "), candidate.index("source-constraints "))
        self.assertLess(candidate.index("/tmp/nija-mmap-probe >"), candidate.index("        if pip install "))
        self.assertIn("c++ -std=c++17 -Wall -Wextra -Werror", candidate)
        self.assertIn("COPY --from=alpine-dependencies /opt/nija-xgboost-backport", candidate)
        self.assertIn(check.XGBOOST_NEW_CALL.decode(), check.XGBOOST_MMAP_PROBE)
        self.assertNotIn(check.XGBOOST_OLD_CALL.decode(), check.XGBOOST_MMAP_PROBE)
        self.assertIn("static_assert(sizeof(off_t) == 8", check.XGBOOST_MMAP_PROBE)
        self.assertIn("(off_t{1} << 33) + 17", check.XGBOOST_MMAP_PROBE)

    def test_hash_pinned_installer_precedes_isolated_build_constraints(self) -> None:
        candidate = prepare.prepare_candidate(self.source)
        self.assertIn("pip @ " + check.PIP_URL + " --hash=sha256:" + check.PIP_SHA256, candidate)
        bootstrap = candidate.index("--report /opt/nija-pip-bootstrap.json")
        self.assertLess(bootstrap, candidate.index("RUN python -m venv /opt/nija-build-tools"))
        self.assertLess(bootstrap, candidate.index("--build-constraint /opt/nija-build-constraints.txt"))
        self.assertIn("--only-binary=:all: --require-hashes --report /opt/nija-pip-bootstrap.json", candidate)
        self.assertIn("python -I -S /opt/alpine_runtime_candidate_checks.py pip-bootstrap", candidate)
        for artifact in ("nija-pip-bootstrap.json", "nija-pip-bootstrap-requirements.txt",
                         "nija-pip-bootstrap-verification.json"):
            self.assertIn("COPY --from=alpine-dependencies /opt/" + artifact + " /opt/" + artifact, candidate)

    def test_refuses_duplicate_base_and_additional_os_mutation(self) -> None:
        for suffix in ("\nARG PYTHON_BASE=unexpected\n", "\nRUN apt-get install extra\n"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                prepare.prepare_candidate(self.source + suffix)

    def test_never_overwrites_production_or_overlaps_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "Dockerfile"
            target = Path(directory) / "candidate"
            source.write_text(self.source, encoding="utf-8")
            for output, manifest in ((source, target), (target, source), (target, target)):
                argv = ["prepare", "--source", str(source), "--output", str(output),
                        "--manifest", str(manifest)]
                with self.subTest(output=output, manifest=manifest):
                    with patch("sys.argv", argv), self.assertRaises(SystemExit) as error:
                        prepare.main()
                    self.assertEqual(error.exception.code, 2)
                    self.assertEqual(source.read_text(encoding="utf-8"), self.source)


class SourceArchiveEvidenceTests(unittest.TestCase):
    """Source-built runtime pins require their authentic distribution hashes."""

    def setUp(self) -> None:
        self.report = {"install": [{
            "metadata": {"name": name, "version": version},
            "download_info": {
                "url": check.SOURCE_URLS[name],
                "archive_info": {"hashes": {"sha256": digest}},
            },
        } for name, (version, digest) in check.SOURCE_ARCHIVES.items()]}
        xgboost = next(row for row in self.report["install"] if row["metadata"]["name"] == "xgboost")
        xgboost["download_info"] = {
            "url": (check.XGBOOST_DIRECTORY / check.XGBOOST_DERIVED_NAME).as_uri(),
            "archive_info": {"hashes": {"sha256": check.XGBOOST_DERIVED_SHA256}},
        }
        # This class tests pip's acquisition contract; provenance byte tampering
        # is tested separately below without mocking its verifier.
        provenance = patch.object(check, "verify_xgboost_source", return_value={
            "original_sha256": check.SOURCE_ARCHIVES["xgboost"][1],
            "upstream_commit": check.XGBOOST_UPSTREAM_COMMIT,
        })
        self.provenance = provenance.start()
        self.addCleanup(provenance.stop)

    def test_accepts_complete_sources_with_explicit_derived_xgboost_identity(self) -> None:
        verified = check.verify_source_archives(self.report)
        self.assertEqual(set(verified), set(check.SOURCE_ARCHIVES))
        self.assertIn("not original PyPI", verified["xgboost"]["source_kind"])
        self.provenance.assert_called_once_with(check.XGBOOST_DIRECTORY)

    def test_constraints_bind_all_sources_before_build_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            constraints = Path(directory) / "source-constraints.txt"
            check.write_source_constraints(constraints)
            lines = constraints.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), len(check.SOURCE_ARCHIVES))
            for name, (_, digest) in check.SOURCE_ARCHIVES.items():
                if name == "xgboost":
                    url = (check.XGBOOST_DIRECTORY / check.XGBOOST_DERIVED_NAME).as_uri()
                    self.assertIn(name + " @ " + url + "#sha256=" + check.XGBOOST_DERIVED_SHA256, lines)
                else:
                    self.assertIn(name + " @ " + check.SOURCE_URLS[name] + "#sha256=" + digest, lines)

    def test_rejects_original_or_wrong_local_xgboost_archive(self) -> None:
        for url, digest, version in (
            (check.SOURCE_URLS["xgboost"], check.SOURCE_ARCHIVES["xgboost"][1], "2.0.3"),
            ("file:///tmp/xgboost-2.0.3.tar", check.XGBOOST_DERIVED_SHA256, "2.0.3"),
            ((check.XGBOOST_DIRECTORY / check.XGBOOST_DERIVED_NAME).as_uri(), "0" * 64, "2.0.3"),
            ((check.XGBOOST_DIRECTORY / check.XGBOOST_DERIVED_NAME).as_uri(), check.XGBOOST_DERIVED_SHA256, "2.1.0"),
        ):
            report = copy.deepcopy(self.report)
            row = next(row for row in report["install"] if row["metadata"]["name"] == "xgboost")
            row["download_info"]["url"] = url
            row["download_info"]["archive_info"]["hashes"]["sha256"] = digest
            row["metadata"]["version"] = version
            with self.subTest(url=url, digest=digest, version=version), self.assertRaises(RuntimeError):
                check.verify_source_archives(report)

    def test_openssl_normalizes_actual_cpython_tuple_to_cryptography_version(self) -> None:
        for patch_version in (10, 11):
            with self.subTest(patch_version=patch_version):
                version_text = f"OpenSSL 3.5.{patch_version} 1 Dec 2026"
                system_version = check.verify_python_openssl(version_text, (3, 5, 0, patch_version, 0))
                self.assertEqual(system_version, (3, 5, patch_version))
                self.assertEqual(system_version, check.verify_runtime_openssl_text(version_text))

    def test_openssl_rejects_older_patch_and_unreviewed_newer_branch(self) -> None:
        check.verify_system_openssl((3, 5, 0, 10, 0))
        check.verify_system_openssl((3, 5, 10))
        for version in ((3, 5, 0, 9, 0), (3, 5, 0, 10), (3, 6, 0, 1, 0), (4, 0, 0, 0, 0)):
            with self.subTest(version=version), self.assertRaises(RuntimeError):
                check.verify_system_openssl(version)
        self.assertEqual(check.verify_python_openssl("OpenSSL 3.5.10 1 Dec 2026", (3, 5, 0, 10, 0)), (3, 5, 10))
        for text, version in (
            ("OpenSSL 3.5.9", (3, 5, 0, 9, 0)),
            ("OpenSSL 3.5.10", (3, 5, 0, 9, 0)),
            ("OpenSSL 3.5.10", (3, 5, 10, 0, 0)),
            ("OpenSSL 3.5.11", (3, 5, 0, 10, 0)),
            ("OpenSSL 3.6.1", (3, 6, 0, 1, 0)),
            ("OpenSSL 4.0.0", (4, 0, 0, 0, 0)),
        ):
            with self.subTest(text=text, version=version), self.assertRaises(RuntimeError):
                check.verify_python_openssl(text, version)

    def test_openssl_rejects_malformed_tuples_and_changed_reserved_fields(self) -> None:
        for version in (None, "3.5.10", [3, 5, 0, 10, 0], (), (3, 5, 10),
                        (3, 5, 0, 10), (3, 5, 0, 10, 0, 0), (3, 5, 0, "10", 0),
                        (3, 5, 0, 10.0, 0), (3, 5, 0, -1, 0), (3, 5, 0, 256, 0),
                        (3, 5, False, 10, 0), (3, 5, 0, True, 0), (3, 5, 0, 10, False)):
            with self.subTest(version=version), self.assertRaisesRegex(RuntimeError, "tuple is malformed"):
                check.verify_python_openssl("OpenSSL 3.5.10", version)
        for version in ((3, 5, 1, 10, 0), (3, 5, 0, 10, 15)):
            with self.subTest(version=version), self.assertRaisesRegex(RuntimeError, "version evidence disagrees"):
                check.verify_python_openssl("OpenSSL 3.5.10", version)

    def test_rejects_observed_vulnerable_vendored_openssl_and_prereleases(self) -> None:
        self.assertEqual(check.verify_runtime_openssl_text("OpenSSL 3.5.10 1 Dec 2026"), (3, 5, 10))
        for version in ("OpenSSL 4.0.1 9 Jun 2026", "OpenSSL 3.6.1 1 Jan 2026",
                        "OpenSSL 3.5.9", "OpenSSL 3.5.10-dev", "LibreSSL 4.1.0", "", "OpenSSL 3.5"):
            with self.subTest(version=version), self.assertRaises(RuntimeError):
                check.verify_runtime_openssl_text(version)

    def test_pep517_backend_constraints_enforce_original_wheel_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            constraints = Path(directory) / "build-constraints.txt"
            check.write_build_constraints(constraints)
            lines = constraints.read_text().splitlines()
            self.assertEqual(set(check.BUILD_ARCHIVES), {"maturin", "cffi", "setuptools", "pycparser"})
            self.assertEqual(len(lines), 4)
            for name, (_, digest, url) in check.BUILD_ARCHIVES.items():
                self.assertIn(name + " @ " + url + "#sha256=" + digest, lines)
            changed = copy.deepcopy(check.BUILD_ARCHIVES)
            changed["maturin"] = ("1.16.0", "0" * 64, "https://example.invalid/maturin-1.16.0-any.whl")
            with patch.object(check, "BUILD_ARCHIVES", changed), self.assertRaises(RuntimeError):
                check.write_build_constraints(constraints)

    def test_sqlite_requires_runtime_source_package_and_loaded_bytes_to_agree(self) -> None:
        package = {"pkginfo": {"pkgver": ["3.54.1-r100"], "pkgname": ["sqlite-libs"]},
                   "library_sha256": {"usr/lib/libsqlite3.so.0.8.6": "a" * 64}}
        loaded = {"/usr/lib/libsqlite3.so.0.8.6": "a" * 64}
        installed = "P:sqlite-libs\nV:3.54.1-r100\no:sqlite\n\nP:other\nV:1\n"
        check.verify_sqlite_identity(package, check.SQLITE_SOURCE_ID, "3.54.1", loaded, installed)
        for source, version, libraries, database in (
            (check.SQLITE_SOURCE_ID + "-modified", "3.54.1", loaded, installed),
            (check.SQLITE_SOURCE_ID, "3.53.4", loaded, installed),
            (check.SQLITE_SOURCE_ID, "3.54.1", {"/usr/lib/libsqlite3.so.0.8.6": "b" * 64}, installed),
            (check.SQLITE_SOURCE_ID, "3.54.1", loaded, installed.replace("3.54.1-r100", "3.53.4-r0")),
            (check.SQLITE_SOURCE_ID, "3.54.1", loaded, installed + "\nP:sqlite-libs\nV:3.54.1-r100\n"),
        ):
            with self.subTest(source=source, version=version), self.assertRaises(RuntimeError):
                check.verify_sqlite_identity(package, source, version, libraries, database)

    def test_native_library_inventory_rejects_missing_and_nonpackage_paths(self) -> None:
        for maps in ("", "0000-0001 r-xp 0000 00:01 1 /tmp/libsqlite3.so.0\n"):
            with self.subTest(maps=maps), self.assertRaises(RuntimeError):
                check.loaded_library_hashes(maps, "libsqlite3.so")

    def test_private_hashed_openssl_cannot_hide_beside_the_system_library(self) -> None:
        normal = "0000-1000 r-xp 0000 00:01 1 /usr/lib/libssl.so.3\n"
        private = ("1000-2000 r-xp 0000 00:01 2 "
                   "/usr/local/lib/python3.11/site-packages/psycopg2_binary.libs/libssl-5babfe3f.so.1.1\n")
        with patch.object(check.Path, "is_file", return_value=True), \
                patch.object(check.Path, "read_bytes", return_value=b"synthetic-library"):
            self.assertEqual(len(check.loaded_library_hashes(normal, "libssl.so")), 1)
            with self.assertRaisesRegex(RuntimeError, "signed OS package"):
                check.loaded_library_hashes(normal + private, "libssl.so")

    def test_libpq_version_rejects_old_headers_old_runtime_and_mismatch(self) -> None:
        check.verify_libpq_versions(180007, 180007)
        for compiled, runtime in ((160000, 180007), (180007, 160000), (180006, 180006),
                                  (190000, 190000), ("180007", 180007), (True, True)):
            with self.subTest(compiled=compiled, runtime=runtime), self.assertRaises(RuntimeError):
                check.verify_libpq_versions(compiled, runtime)

    def test_rejects_missing_and_duplicate_source_distribution(self) -> None:
        for rows in (self.report["install"][:-1], self.report["install"] + self.report["install"][:1]):
            with self.subTest(length=len(rows)), self.assertRaises(RuntimeError):
                check.verify_source_archives({"install": rows})

    def test_rejects_changed_hash_or_version(self) -> None:
        for field in ("hash", "version"):
            report = copy.deepcopy(self.report)
            if field == "hash":
                report["install"][0]["download_info"]["archive_info"]["hashes"]["sha256"] = "0" * 64
            else:
                report["install"][0]["metadata"]["version"] = "0.0.0"
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                check.verify_source_archives(report)

    def test_rejects_untrusted_or_unauthenticated_archive_locations(self) -> None:
        for url in ("http://files.pythonhosted.org/package.tar.gz",
                    "https://example.invalid/package.tar.gz",
                    "https://anonymous@files.pythonhosted.org/package.tar.gz"):
            report = copy.deepcopy(self.report)
            report["install"][0]["download_info"]["url"] = url
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                check.verify_source_archives(report)

    def test_checks_all_runtime_pins_without_package_execution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            requirements = Path(directory) / "requirements.txt"
            requirements.write_text("example-package[feature]==1.2.3\n", encoding="utf-8")
            with patch.object(check.importlib.metadata, "version", return_value="1.2.4"):
                with self.assertRaises(RuntimeError):
                    check.verify_pins(requirements)
            requirements.write_text("example-package>=1.2.3\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                check.verify_pins(requirements)

    def test_candidate_setuptools_override_is_hash_and_report_bound(self) -> None:
        requirements = (
            "setuptools @ " + check.SETUPTOOLS_CANDIDATE_URL
            + " --hash=sha256:" + check.SETUPTOOLS_CANDIDATE_SHA256 + "\n"
        )
        report = {"install": [{
            "metadata": {"name": "setuptools", "version": check.SETUPTOOLS_CANDIDATE_VERSION},
            "download_info": {
                "url": check.SETUPTOOLS_CANDIDATE_URL,
                "archive_info": {"hashes": {"sha256": check.SETUPTOOLS_CANDIDATE_SHA256}},
            },
        }]}
        result = check.verify_candidate_setuptools(
            report, requirements, check.SETUPTOOLS_CANDIDATE_VERSION,
        )
        self.assertEqual(result["requirements_pin"], "84.1.0")
        self.assertEqual(result["installed_version"], check.SETUPTOOLS_CANDIDATE_VERSION)
        with tempfile.TemporaryDirectory() as directory:
            pins = Path(directory) / "requirements.txt"
            pins.write_text("setuptools==84.1.0\n")
            with patch.object(check.importlib.metadata, "version", return_value="84.2.1"):
                self.assertEqual(
                    check.verify_pins(pins, check.RUNTIME_PIN_OVERRIDES),
                    {"setuptools": "84.2.1"},
                )
                with self.assertRaises(RuntimeError):
                    check.verify_pins(pins)
            pins.write_text("setuptools==84.0.0\n")
            with patch.object(check.importlib.metadata, "version", return_value="84.2.1"):
                with self.assertRaises(RuntimeError):
                    check.verify_pins(pins, check.RUNTIME_PIN_OVERRIDES)

    def test_final_apk_inventory_records_both_system_openssl_packages(self) -> None:
        installed = "P:libcrypto3\nV:3.5.10-r0\n\nP:libssl3\nV:3.5.10-r0\n\nP:other\nV:1\n"
        self.assertEqual(
            check.installed_apk_package_versions(installed, {"libcrypto3", "libssl3"}),
            {"libcrypto3": "3.5.10-r0", "libssl3": "3.5.10-r0"},
        )
        for invalid in (
            "P:libcrypto3\nV:3.5.10-r0\n\n",
            installed + "P:libssl3\nV:3.5.10-r0\n\n",
        ):
            with self.subTest(installed_db=invalid), self.assertRaises(RuntimeError):
                check.installed_apk_package_versions(invalid, {"libcrypto3", "libssl3"})

    def test_reuses_existing_isolated_startup_probe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            probe = Path(directory) / "probe.py"
            check.prepare_startup_probe(probe)
            content = probe.read_text(encoding="utf-8")
            ast.parse(content)
            self.assertIn("ISOLATED_STARTUP_BOUNDARY_REACHED", content)
            self.assertIn('"NIJA_RUNTIME_EXECUTION_AUTHORITY": "0"', content)
            self.assertIn('"NIJA_RUNTIME_TRADING_STATE": "OFF"', content)


class XGBoostBackportBoundaryTests(unittest.TestCase):
    """Reject unauthenticated source, unsafe members and changed derived evidence."""

    @staticmethod
    def archive(names: list[str], link: bool = False) -> bytes:
        """Create tiny synthetic tar members without any package execution."""
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            for name in names:
                member = tarfile.TarInfo(name)
                data = b"synthetic source"
                if link:
                    member.type, member.linkname = tarfile.SYMTYPE, "/tmp/target"
                    archive.addfile(member)
                else:
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
        return output.getvalue()

    def test_original_archive_is_hashed_before_tar_processing(self) -> None:
        with patch.object(check.tarfile, "open", side_effect=AssertionError("must not inspect untrusted tar")):
            with self.assertRaisesRegex(RuntimeError, "original XGBoost archive checksum"):
                check.derive_xgboost_source(b"not the authenticated source")

    def test_rejects_unsafe_duplicate_or_linked_original_members(self) -> None:
        for names, link in ((["../escape"], False), (["/absolute"], False),
                            (["xgboost-2.0.3/file"] * 2, False), (["xgboost-2.0.3/file"], True)):
            original = self.archive(names, link)
            pins = {"xgboost": ("2.0.3", hashlib.sha256(original).hexdigest())}
            with self.subTest(names=names, link=link), patch.object(check, "SOURCE_ARCHIVES", pins):
                with self.assertRaisesRegex(RuntimeError, "archive member boundary"):
                    check.derive_xgboost_source(original)

    def test_rejects_unexpected_original_mmap_member(self) -> None:
        original = self.archive([check.XGBOOST_MEMBER])
        pins = {"xgboost": ("2.0.3", hashlib.sha256(original).hexdigest())}
        with patch.object(check, "SOURCE_ARCHIVES", pins), self.assertRaisesRegex(RuntimeError, "mmap call boundary"):
            check.derive_xgboost_source(original)

    def test_redirect_processor_closes_every_non_200_response(self) -> None:
        processor = check._SourceHTTP200()
        for status in (201, 301, 302, 303, 307, 308, 401, 500):
            response = MagicMock(code=status)
            with self.subTest(status=status), self.assertRaises(RuntimeError):
                processor.https_response(None, response)
            response.close.assert_called_once_with()

    def test_download_is_bounded_and_corruption_is_rejected_before_writes(self) -> None:
        for payload in (b"corrupt archive", b"x" * (2 * 1024 * 1024 + 1)):
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "new-evidence"
                response = MagicMock()
                response.__enter__.return_value = response
                response.read.return_value = payload
                opener = MagicMock()
                opener.open.return_value = response
                with patch.object(check.urllib.request, "build_opener", return_value=opener), \
                        self.assertRaises(RuntimeError):
                    check.prepare_xgboost_source(output)
                response.read.assert_called_once_with(2 * 1024 * 1024 + 1)
                response.__exit__.assert_called_once()
                self.assertEqual(list(output.iterdir()), [])

    def test_provenance_readback_rejects_changed_archive_patch_or_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            expected = {"synthetic": True}
            values = {"xgboost-2.0.3.upstream.tar.gz": b"original",
                      check.XGBOOST_DERIVED_NAME: b"derived", "mmap-backport.patch": b"patch",
                      "mmap-probe.cc": check.XGBOOST_MMAP_PROBE.encode(),
                      "source-verification.json": json.dumps(expected).encode()}
            for name, data in values.items():
                (output / name).write_bytes(data)
            with patch.object(check, "derive_xgboost_source", return_value=(b"derived", b"patch", expected)):
                self.assertEqual(check.verify_xgboost_source(output), expected)
                for name in values:
                    if name == "xgboost-2.0.3.upstream.tar.gz":
                        continue  # Original authentication has its own negative test.
                    (output / name).write_bytes(b"{}")
                    with self.subTest(name=name), self.assertRaises(RuntimeError):
                        check.verify_xgboost_source(output)
                    (output / name).write_bytes(values[name])
                target = output / "mmap-backport.patch"
                target.unlink()
                target.symlink_to(output / check.XGBOOST_DERIVED_NAME)
                with self.assertRaisesRegex(RuntimeError, "absent or linked"):
                    check.verify_xgboost_source(output)


class PipBootstrapTests(unittest.TestCase):
    """Build constraints require the exact supported, authenticated installer."""

    def test_accepts_original_wheel_with_matching_active_version(self) -> None:
        report = {"install": [{"metadata": {"name": "pip", "version": check.PIP_VERSION},
                               "download_info": {"url": check.PIP_URL,
                                                 "archive_info": {"hashes": {"sha256": check.PIP_SHA256}}}}]}
        requirement = "pip @ " + check.PIP_URL + " --hash=sha256:" + check.PIP_SHA256 + "\n"
        self.assertEqual(check.verify_pip_bootstrap(report, requirement, check.PIP_VERSION)["version"], "26.3")

    def test_rejects_old_installer_missing_hash_and_mismatched_report(self) -> None:
        valid = {"install": [{"metadata": {"name": "pip", "version": check.PIP_VERSION},
                              "download_info": {"url": check.PIP_URL,
                                                "archive_info": {"hashes": {"sha256": check.PIP_SHA256}}}}]}
        requirement = "pip @ " + check.PIP_URL + " --hash=sha256:" + check.PIP_SHA256 + "\n"
        cases = [({}, requirement, check.PIP_VERSION), (valid, requirement, "24.0"),
                 (valid, "pip==26.3\n", check.PIP_VERSION),
                 ({"install": valid["install"] * 2}, requirement, check.PIP_VERSION)]
        for key, value in (("url", "https://example.invalid/pip.whl"),
                           ("archive_info", {"hashes": {"sha256": "0" * 64}})):
            changed = copy.deepcopy(valid)
            changed["install"][0]["download_info"][key] = value
            cases.append((changed, requirement, check.PIP_VERSION))
        for report, constraints, version in cases:
            with self.subTest(report=report, version=version), self.assertRaises(RuntimeError):
                check.verify_pip_bootstrap(report, constraints, version)


if __name__ == "__main__":
    unittest.main()
