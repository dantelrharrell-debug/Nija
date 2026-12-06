"""Exercise the actual CI build step with a local synthetic Docker stand-in."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DockerRetryScopeTests(unittest.TestCase):
    def run_build(self, first_output, second_status=0):
        source = (ROOT / ".github/workflows/build-image.yml").read_text()
        body = source.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0]
        script = textwrap.dedent(body)
        self.assertTrue(script.startswith("# Dockerfiles"))
        with tempfile.TemporaryDirectory() as workspace:
            folder = Path(workspace)
            docker = folder / "docker"
            docker.write_text(
                '#!/bin/bash\n'
                'printf "%s\\n" "$*" >> "$RUNNER_TEMP/calls"\n'
                'if grep -Fq "PYTHON_BASE=public.ecr.aws" <<< "$*"; then\n'
                '  printf "%s\\n" "$FIRST_OUTPUT"; exit 17\n'
                'fi\n'
                'exit "$SECOND_STATUS"\n'
            )
            docker.chmod(0o700)
            env = dict(os.environ, PATH=f"{folder}:{os.defpath}", RUNNER_TEMP=workspace,
                       GITHUB_OUTPUT=str(folder / "status"), GITHUB_SHA="synthetic",
                       GITHUB_REF_NAME="synthetic", FIRST_OUTPUT=first_output,
                       SECOND_STATUS=str(second_status))
            outcome = subprocess.run(["/bin/bash", "-c", script], env=env,
                                     text=True, capture_output=True, timeout=10)
            calls = (folder / "calls").read_text().splitlines()
            status = (folder / "status").read_text()
            return outcome.returncode, calls, status

    def test_public_ecr_throttling_retries_identical_digest(self):
        outcome, calls, status = self.run_build(
            "ERROR: failed HEAD https://public.ecr.aws/v2/docker/library/python/manifests/digest: "
            "429 Too Many Requests"
        )
        self.assertEqual((outcome, len(calls), status), (0, 2, "status=0\n"))
        digests = [re.search(r"@sha256:([0-9a-f]{64})", call)[1] for call in calls]
        self.assertEqual(digests[0], digests[1])

    def test_unrelated_or_unscoped_throttle_does_not_retry(self):
        for line in (
            "ERROR: pip fetch https://pypi.org/simple/ returned 429 Too Many Requests",
            "#2 load metadata for public.ecr.aws/docker/library/python:3.11\n"
            "#6 ERROR: application request returned 429 Too Many Requests",
            "ERROR: public.ecr.aws/docker/library/python:3.11: 403 Forbidden",
        ):
            with self.subTest(line=line):
                outcome, calls, status = self.run_build(line)
                self.assertEqual((outcome, len(calls), status), (17, 1, "status=17\n"))

    def test_failed_fallback_stays_failed(self):
        outcome, calls, status = self.run_build(
            "#2 ERROR: public.ecr.aws/docker/library/python:3.11: "
            "toomanyrequests: Data limit exceeded", second_status=29
        )
        self.assertEqual((outcome, len(calls), status), (29, 2, "status=29\n"))
