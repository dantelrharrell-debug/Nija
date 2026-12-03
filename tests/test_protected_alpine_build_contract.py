"""Verify the protected release can use the isolated image recipe."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prepare = load_script("prepare_alpine_runtime_candidate")
checks = load_script("alpine_runtime_candidate_checks")


class ProtectedBuildContract(unittest.TestCase):
    def setUp(self):
        self.source = (ROOT / "Dockerfile").read_text()
        self.multiline = prepare._RUNTIME_SETUP
        self.singleline = self.multiline.replace(chr(92) + "\n    ", "")

    def test_exact_recipe_is_offline_only_and_retains_entrypoint(self):
        artifact = prepare.prepare_candidate(self.source)
        self.assertIn('CMD ["bash", "scripts/render_entrypoint.sh"]', artifact)
        self.assertIn("USER nija", artifact)
        self.assertIn("RUN ! command -v git", artifact)
        self.assertIn("id -G nija", artifact)
        self.assertIn("--build-constraint /opt/nija-build-constraints.txt", artifact)

    def test_duplicate_equivalent_setup_is_rejected(self):
        self.assertEqual(self.source.count(self.singleline), 1)
        both = self.source.replace(self.singleline, self.singleline + "\n" + self.multiline, 1)
        with self.assertRaisesRegex(ValueError, "expected one exact reviewed runtime setup"):
            prepare.prepare_candidate(both)

    def test_dependency_hashes_cover_the_protected_pins(self):
        requirements = set((ROOT / "requirements.txt").read_text().splitlines())
        for name, (version, digest) in checks.SOURCE_ARCHIVES.items():
            with self.subTest(name=name):
                self.assertIn(f"{name}=={version}", requirements)
                self.assertRegex(digest, r"^[a-f0-9]{64}$")
        workflow = (ROOT / ".github/workflows/kraken-alpine-runtime-candidate.yml").read_text()
        version, _ = checks.SOURCE_ARCHIVES["psycopg2-binary"]
        self.assertIn(f'.name == "psycopg2-binary" and .version == "{version}"', workflow)

    def test_hosted_workflow_keeps_strict_scans_and_offline_runtime(self):
        workflow = (ROOT / ".github/workflows/kraken-alpine-runtime-candidate.yml").read_text()
        self.assertIn("branches: [release/justcall-handoff-only-20261017]", workflow)
        self.assertIn("--severity HIGH,CRITICAL", workflow)
        self.assertIn("fail-build: true", workflow)
        self.assertIn("severity-cutoff: high", workflow)
        self.assertIn("docker run --rm --network none --read-only", workflow)
        self.assertIn("production_deployment_authorized:false", workflow)
        self.assertNotIn("continue-on-error", workflow)

    def _build_report(self):
        version, digest, url = checks.BUILD_ARCHIVES["setuptools"]
        return {"install": [{
            "metadata": {"name": "setuptools", "version": version},
            "download_info": {"url": url, "archive_info": {"hashes": {"sha256": digest}}},
        }]}

    def test_selected_builder_wheel_is_bound_to_the_pin(self):
        report = self._build_report()
        self.assertEqual(checks.verified_setuptools_wheel(report)["scope"], "build-only")
        report["install"][0]["download_info"]["archive_info"]["hashes"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(RuntimeError, "reviewed build backend wheel"):
            checks.verified_setuptools_wheel(report)

    def test_build_dependency_removed_before_final_copy_without_removing_scans(self):
        candidate = prepare.prepare_candidate(self.source)
        remove = candidate.index("RUN python -m pip uninstall --yes setuptools && python -m pip check")
        self.assertLess(remove, candidate.index("RUN python -m pip uninstall --yes pip"))
        self.assertLess(remove, candidate.index("COPY --from=alpine-dependencies /usr/local/lib"))
        workflow = (ROOT / ".github/workflows/kraken-alpine-runtime-candidate.yml").read_text()
        self.assertIn("-I -u /app/scripts/alpine_runtime_candidate_checks.py normal-site", workflow)
        self.assertIn('(.name | ascii_downcase) != "setuptools"', workflow)

    def test_verification_rejects_a_retained_build_backend(self):
        from unittest.mock import patch
        with patch.object(checks.importlib.metadata, "distribution"), \
             self.assertRaisesRegex(RuntimeError, "distribution entered"):
            checks.verify_setuptools_absent()

    def test_verification_rejects_a_loaded_site_hook(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        with patch.object(checks.importlib.metadata, "distribution",
                          side_effect=checks.importlib.metadata.PackageNotFoundError), \
             patch.object(checks.importlib.util, "find_spec", return_value=None), \
             patch.object(checks, "sys", SimpleNamespace(modules={"_distutils_hack": object()})), \
             self.assertRaisesRegex(RuntimeError, "build artifact entered"):
            checks.verify_setuptools_absent()

    def test_normal_site_probe_rejects_no_site_or_active_order_flags(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        with patch.object(checks, "sys", SimpleNamespace(flags=SimpleNamespace(no_site=True))), \
             self.assertRaisesRegex(RuntimeError, "normal site initialization required"):
            checks.verify_normal_site_imports()
        normal = SimpleNamespace(flags=SimpleNamespace(no_site=False), modules={"site": object()})
        with patch.object(checks, "sys", normal), patch.dict(checks.os.environ, {}, clear=True), \
             self.assertRaisesRegex(RuntimeError, "isolated runtime flags missing"):
            checks.verify_normal_site_imports()

    def _scope_inventory(self, extras=(), omit=None):
        import io
        import subprocess
        import sys
        import tarfile
        from textwrap import dedent

        workflow = (ROOT / ".github/workflows/kraken-alpine-runtime-candidate.yml").read_text()
        step = workflow.split("Record scanner component scope from the exact image filesystem", 1)[1]
        program = dedent(step.split("python -I -c '\n", 1)[1].split("\n          ' ", 1)[0])
        required = [
            "usr/local/bin/python3.11",
            "lib/apk/db/installed",
            "opt/nija-pip-bootstrap-verification.json",
        ]
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode="w") as archive:
            for path in [p for p in required if p != omit] + list(extras):
                archive.addfile(tarfile.TarInfo(path))
        return subprocess.run(
            [sys.executable, "-I", "-c", program, "fixture-image"],
            input=payload.getvalue(), capture_output=True, check=False,
        )

    def test_scope_accepts_complete_runtime_without_build_backend(self):
        import json
        result = self._scope_inventory()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        report = json.loads(result.stdout)
        self.assertEqual(report["image_id"], "fixture-image")
        self.assertEqual(report["runtime_setuptools_entries"], [])

    def test_scope_rejects_leftover_build_backend_files(self):
        for path in ("setuptools/__init__.py", "setuptools-84.1.0.dist-info/METADATA",
                     "_distutils_hack/__init__.py", "distutils-precedence.pth"):
            with self.subTest(path=path):
                result = self._scope_inventory(["usr/local/lib/python3.11/site-packages/" + path])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"Build-only setuptools artifacts are still present", result.stderr)

    def test_scope_still_rejects_an_incomplete_tree_or_runtime_pip(self):
        result = self._scope_inventory(omit="lib/apk/db/installed")
        self.assertIn(b"Incomplete candidate filesystem inventory", result.stderr)
        result = self._scope_inventory(["usr/local/bin/pip3.11"])
        self.assertIn(b"Build-only installer files are still present", result.stderr)
