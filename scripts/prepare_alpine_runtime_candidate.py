#!/usr/bin/env python3
"""Derive an isolated Alpine experiment without editing the production recipe.

Only operating-system setup and dependency compilation change. All existing
source patchers, authority guards, metadata injection and entrypoints survive.
This candidate does not authorize a deployment or certify vulnerability gates.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re


PYTHON_BASE = (
    "python:3.11.18-alpine3.24@sha256:"
    "7fbad8e4652eae0186429a6f26cf5b23e27e8c6fd7ac4d0cfd7a6988cdeea1e1"
)
AMD64_MANIFEST = "sha256:769f2b47fc4722cc68ce31b9629672b2253919ce8286197c9d4fec7bf44c9ae5"

_GIT_SETUP = (
    "RUN apt-get update && apt-get install -y --no-install-recommends git "
    "&& rm -rf /var/lib/apt/lists/*"
)
_RUNTIME_SETUP = (
    "RUN apt-get update && apt-get upgrade -y && apt-get install -y "
    "--no-install-recommends redis-tools && \\\n"
    "    rm -rf /var/lib/apt/lists/* && ! command -v git"
)
_USER_SETUP = "RUN groupadd -r nija && useradd -r -g nija -u 1000 nija"
_SECRET_GROUP = (
    "RUN (getent group 1000 >/dev/null || groupadd --gid 1000 render-secrets) && \\\n"
    "    usermod -a -G 1000 nija && \\\n"
    "    id -G nija | tr ' ' '\\n' | grep -qx 1000"
)
_HOME_SETUP = "    usermod --home /home/nija --shell /bin/bash nija && \\\n"


def _apk_setup(packages: str, scope: str) -> str:
    """Retain the signed indexes actually consumed under the base's trust keys."""
    evidence = "/opt/nija-" + scope + "-apk-evidence"
    return f"""\
RUN set -eu; \\
    mkdir -p /tmp/nija-apk-cache {evidence}; \\
    apk --cache-dir /tmp/nija-apk-cache update; \\
    apk --cache-dir /tmp/nija-apk-cache upgrade; \\
    apk --cache-dir /tmp/nija-apk-cache add {packages}; \\
    set -- /tmp/nija-apk-cache/APKINDEX.*.tar.gz; test -f "$1"; \\
    cp "$@" {evidence}/; \\
    cp /lib/apk/db/installed {evidence}/installed-db; \\
    cp /etc/apk/repositories {evidence}/repositories; \\
    cp -R /etc/apk/keys {evidence}/trusted-keys; \\
    apk --version > {evidence}/apk-version.txt; \\
    apk info -vv > /opt/nija-{scope}-apk-installed.txt; \\
    (cd {evidence} && find . -type f ! -name SHA256SUMS.txt -exec sha256sum '{{}}' ';' > SHA256SUMS.txt); \\
    rm -rf /tmp/nija-apk-cache
"""


_BUILD_SETUP = """\
# Native build tools and compilers exist only in this intermediate stage.
FROM ${PYTHON_BASE} AS alpine-dependencies
""" + _apk_setup("build-base linux-headers", "build") + """\
RUN python -m venv /opt/nija-build-tools && \\
    printf '%s\\n' \\
      'cmake==3.31.10 --hash=sha256:678fc23db37cc69f01e18eb28790450ecc9401fd2fcd43364cc18f92330c12c2' \\
      'ninja==1.13.0 --hash=sha256:b4f2a072db3c0f944c32793e91532d8948d20d9ab83da9c0c7c15b5768072200' \\
      > /opt/nija-build-tools-requirements.txt && \\
    /opt/nija-build-tools/bin/python -m pip install --disable-pip-version-check \\
      --no-cache-dir --only-binary=:all: --require-hashes \\
      --report /opt/nija-build-tools-install.json \\
      -r /opt/nija-build-tools-requirements.txt && \\
    mkdir /opt/nija-native-tools && \\
    ln -s /opt/nija-build-tools/bin/cmake /opt/nija-native-tools/cmake && \\
    ln -s /opt/nija-build-tools/bin/ninja /opt/nija-native-tools/ninja
ENV PATH="/opt/nija-native-tools:${PATH}"
ENV CMAKE_BUILD_PARALLEL_LEVEL=2
WORKDIR /app
COPY requirements.txt .
COPY --from=nija-candidate-support /alpine_runtime_candidate_checks.py /opt/alpine_runtime_candidate_checks.py
RUN python -I -S /opt/alpine_runtime_candidate_checks.py source-constraints \\
      --output /opt/nija-source-constraints.txt
"""

_BUILD_FINISH = """\
RUN python -m pip check && \\
    python -I -S /opt/alpine_runtime_candidate_checks.py build && \\
    apk info -vv > /opt/nija-build-apk-installed.txt

"""

_DEPENDENCY_COPY = """\
# Copy complete unchanged runtime dependencies, excluding the build-tool venv.
COPY --from=alpine-dependencies /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=alpine-dependencies /usr/local/bin /usr/local/bin
COPY --from=alpine-dependencies /opt/alpine_runtime_candidate_checks.py /app/scripts/alpine_runtime_candidate_checks.py
COPY --from=alpine-dependencies /opt/nija-pip-install.json /opt/nija-pip-install.json
COPY --from=alpine-dependencies /opt/nija-build-tools-install.json /opt/nija-build-tools-install.json
COPY --from=alpine-dependencies /opt/nija-build-apk-installed.txt /opt/nija-build-apk-installed.txt
COPY --from=alpine-dependencies /opt/nija-source-build-verification.json /opt/nija-source-build-verification.json
COPY --from=alpine-dependencies /opt/nija-source-constraints.txt /opt/nija-source-constraints.txt
COPY --from=alpine-dependencies /opt/nija-build-apk-evidence /opt/nija-build-apk-evidence
COPY --from=release-metadata /opt/nija-metadata-apk-evidence /opt/nija-metadata-apk-evidence
COPY --from=release-metadata /opt/nija-metadata-apk-installed.txt /opt/nija-metadata-apk-installed.txt
"""


def _replace_once(source: str, old: str, new: str) -> str:
    """Refuse an unexpected recipe instead of guessing at an OS transformation."""
    pattern = re.compile(r"(?m)^" + re.escape(old.rstrip("\n")) + r"$")
    if len(list(pattern.finditer(source))) != 1:
        raise ValueError("production recipe no longer matches the reviewed candidate transformation")
    return pattern.sub(lambda match: new.rstrip("\n"), source, count=1)


def prepare_candidate(source: str) -> str:
    """Return the candidate while preserving the production startup instructions."""
    if len(re.findall(r"^ARG PYTHON_BASE=.+$", source, flags=re.MULTILINE)) != 1:
        raise ValueError("expected one global Python base argument")
    source = re.sub(
        r"^ARG PYTHON_BASE=.+$", "ARG PYTHON_BASE=" + PYTHON_BASE,
        source, count=1, flags=re.MULTILINE,
    )
    dependency_start = "# PyPI/CDN 5xx responses"
    dependency_end = "COPY scripts/ scripts/"
    if source.count(dependency_start) != 1 or source.count(dependency_end) != 1:
        raise ValueError("unrecognized production dependency install boundary")
    before, remainder = source.split(dependency_start, 1)
    install, after = remainder.split(dependency_end, 1)
    install = dependency_start + install
    if (install.count("        if pip install ") != 1 or
            "--report /opt/nija-pip-install.json -r requirements.txt" not in install):
        raise ValueError("expected the existing bounded pinned dependency installer")
    install = install.replace(
        "--report /opt/nija-pip-install.json -r requirements.txt",
        "--report /opt/nija-pip-install.json -r requirements.txt -c /opt/nija-source-constraints.txt",
        1,
    )
    source = before + _DEPENDENCY_COPY + dependency_end + after
    source = _replace_once(
        source, "FROM ${PYTHON_BASE} AS release-metadata",
        _BUILD_SETUP + install + _BUILD_FINISH + "FROM ${PYTHON_BASE} AS release-metadata",
    )
    source = _replace_once(source, _GIT_SETUP, _apk_setup("bash git", "metadata"))
    source = _replace_once(
        source, _RUNTIME_SETUP,
        "# Preserve redis-cli diagnostics through the signed distribution package.\n"
        "# The bundled Redis server is inventoried and never launched by this candidate.\n"
        + _apk_setup("bash coreutils findutils grep sed libgcc libstdc++ libgomp redis", "runtime")
        + "RUN ! command -v git",
    )
    source = _replace_once(
        source, _USER_SETUP,
        "RUN addgroup -S nija && adduser -S -D -u 1000 -G nija \\\n"
        "      -h /home/nija -s /bin/bash nija",
    )
    source = _replace_once(
        source, _SECRET_GROUP,
        "RUN (getent group 1000 >/dev/null || addgroup -g 1000 render-secrets) && \\\n"
        "    addgroup nija \"$(getent group 1000 | cut -d: -f1)\" && \\\n"
        "    id -G nija | tr ' ' '\\n' | grep -qx 1000",
    )
    source = _replace_once(
        source, _HOME_SETUP,
        "    test \"$(getent passwd nija | cut -d: -f6-7)\" = '/home/nija:/bin/bash' && \\\n",
    )
    if any(token in source for token in ("apt-get ", "groupadd ", "useradd ", "usermod ")):
        raise ValueError("unconverted distribution-specific instruction")
    return source


def main() -> None:
    """Write an isolated recipe and a verifiable source transformation record."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("Dockerfile"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    if args.source.resolve() in {args.output.resolve(), args.manifest.resolve()}:
        parser.error("candidate outputs must not overwrite the production recipe")
    if args.output.resolve() == args.manifest.resolve():
        parser.error("candidate recipe and manifest need separate paths")
    raw = args.source.read_bytes()
    candidate = prepare_candidate(raw.decode("utf-8")).encode("utf-8")
    args.output.write_bytes(candidate)
    args.manifest.write_text(json.dumps({
        "schema": "nija-isolated-alpine-runtime-candidate-v1",
        "source_dockerfile_sha256": hashlib.sha256(raw).hexdigest(),
        "candidate_dockerfile_sha256": hashlib.sha256(candidate).hexdigest(),
        "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "python_base": PYTHON_BASE,
        "amd64_base_manifest": AMD64_MANIFEST,
        "runtime_requirements_changed": False,
        "production_recipe_changed": False,
        "production_deployment_authorized": False,
        "known_unresolved_evidence": "Alpine 3.24 still publishes SQLite 3.53.4; all scanner gates remain enforced.",
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
