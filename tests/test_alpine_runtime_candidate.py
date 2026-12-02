"""Reject candidate recipe drift and tampered dependency acquisition evidence."""

from __future__ import annotations

import ast
import copy
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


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
        self.assertIn('test ! -L scripts/alpine_runtime_candidate_checks.py', workflow)
        self.assertIn('cp scripts/alpine_runtime_candidate_checks.py "$RUNNER_TEMP/nija-alpine-support/"', workflow)
        self.assertIn("scripts/*", (ROOT / ".dockerignore").read_text())
        self.assertNotIn("!scripts/alpine_runtime_candidate_checks.py", (ROOT / ".dockerignore").read_text())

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

    def test_accepts_complete_original_source_pins(self) -> None:
        self.assertEqual(set(check.verify_source_archives(self.report)), set(check.SOURCE_ARCHIVES))

    def test_constraints_bind_all_sources_before_build_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            constraints = Path(directory) / "source-constraints.txt"
            check.write_source_constraints(constraints)
            lines = constraints.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), len(check.SOURCE_ARCHIVES))
            for name, (_, digest) in check.SOURCE_ARCHIVES.items():
                self.assertIn(name + " @ " + check.SOURCE_URLS[name] + "#sha256=" + digest, lines)

    def test_openssl_rejects_older_patch_and_unreviewed_newer_branch(self) -> None:
        check.verify_system_openssl((3, 5, 10, 0, 0))
        for version in ((3, 5, 9, 0, 0), (3, 6, 1, 0, 0), (4, 0, 0, 0, 0)):
            with self.subTest(version=version), self.assertRaises(RuntimeError):
                check.verify_system_openssl(version)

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

    def test_reuses_existing_isolated_startup_probe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            probe = Path(directory) / "probe.py"
            check.prepare_startup_probe(probe)
            content = probe.read_text(encoding="utf-8")
            ast.parse(content)
            self.assertIn("ISOLATED_STARTUP_BOUNDARY_REACHED", content)
            self.assertIn('"NIJA_RUNTIME_EXECUTION_AUTHORITY": "0"', content)
            self.assertIn('"NIJA_RUNTIME_TRADING_STATE": "OFF"', content)


if __name__ == "__main__":
    unittest.main()
