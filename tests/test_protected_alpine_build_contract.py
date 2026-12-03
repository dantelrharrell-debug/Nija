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
