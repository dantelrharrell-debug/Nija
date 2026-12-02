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


_SQLITE_SETUP = """\
# Build an explicitly experimental SQLite package on the same supported Alpine.
FROM ${PYTHON_BASE} AS sqlite-backport-builder
""" + _apk_setup("bash abuild=3.17.0-r0 build-base readline-dev tcl-dev", "sqlite-build") + """\
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ENV SOURCE_DATE_EPOCH=1792184152
COPY --from=nija-candidate-support /sqlite_backport_candidate.py /opt/sqlite_backport_candidate.py
RUN python -I -S /opt/sqlite_backport_candidate.py acquire --output /opt/nija-sqlite-backport && \\
    mkdir -p /work/nija-experimental/sqlite && \\
    cp /opt/nija-sqlite-backport/APKBUILD /work/nija-experimental/sqlite/APKBUILD
WORKDIR /work/nija-experimental/sqlite
# No signer is mounted while upstream build/test code runs.
RUN set -eu; \\
    ABUILD_CONF=/dev/null ABUILD_USERCONF=/dev/null JOBS=2 \\
      abuild -F -K -P /opt/nija-sqlite-backport/packages -s /opt/nija-sqlite-backport/sources \\
        set_source_date validate builddeps clean fetch unpack prepare mkusers build \\
        2>&1 | tee /opt/nija-sqlite-backport/abuild-compile.log
RUN set -eu; \\
    cd src/sqlite-src-3540100; \\
    ./configure --enable-session --enable-fts5 --disable-readline --with-tcl=/usr/lib \\
      2>&1 | tee /opt/nija-sqlite-backport/testfixture-configure.log; \\
    make -j2 testfixture 2>&1 | tee /opt/nija-sqlite-backport/testfixture-build.log; \\
    for regression in ext/fts5/test/fts5prefix2.test ext/fts5/test/fts5corruptB.test ext/session/sessioncorrupt.test; do \\
      ./testfixture "$regression" 2>&1 | tee "/opt/nija-sqlite-backport/$(basename "$regression").log"; \\
    done; \\
    sha256sum testfixture sqlite3.c > /opt/nija-sqlite-backport/testfixture-sha256.txt
# This ephemeral CI key authenticates build origin only, never source approval.
# abuild's index verifies each signed APK through its command-local APK value.
# Prepare that private keyring first; never add this key to system trust.
RUN --mount=type=secret,id=nija-sqlite-ci-key,target=/run/secrets/nija-sqlite-ci.rsa,required=true,mode=0400 \\
    set -eu; \\
    openssl pkey -in /run/secrets/nija-sqlite-ci.rsa -pubout \\
      -out /opt/nija-sqlite-backport/nija-sqlite-ci.rsa.pub; \\
    mkdir -m 700 /tmp/nija-sqlite-trust; \\
    trap 'rm -rf /tmp/nija-sqlite-trust' EXIT; \\
    cp /opt/nija-sqlite-backport/nija-sqlite-ci.rsa.pub /tmp/nija-sqlite-trust/; \\
    export ABUILD_CONF=/dev/null ABUILD_USERCONF=/dev/null JOBS=2 \\
      PACKAGER_PRIVKEY=/run/secrets/nija-sqlite-ci.rsa \\
      PACKAGER_PUBKEY=/opt/nija-sqlite-backport/nija-sqlite-ci.rsa.pub sigtype=RSA256 \\
      PACKAGER='NIJA isolated CI experiment; not an Alpine release or independent approval'; \\
    abuild-sign --installed; \\
    APK='apk --no-network --keys-dir /tmp/nija-sqlite-trust' \\
      abuild -F -K -P /opt/nija-sqlite-backport/packages -s /opt/nija-sqlite-backport/sources \\
        rootpkg index 2>&1 | tee /opt/nija-sqlite-backport/abuild-package.log; \\
    apk --no-network --keys-dir /tmp/nija-sqlite-trust verify \\
      /opt/nija-sqlite-backport/packages/nija-experimental/x86_64/sqlite-libs-3.54.1-r100.apk \\
      2>&1 | tee /opt/nija-sqlite-backport/apk-signature-verification.log; \\
    rm -rf /tmp/nija-sqlite-trust
RUN python -I -S /opt/sqlite_backport_candidate.py package --output /opt/nija-sqlite-backport && \\
    (cd /opt/nija-sqlite-backport && find . -type f ! -name SHA256SUMS.txt \\
      -exec sha256sum '{}' ';' > SHA256SUMS.txt)

"""

_BUILD_SETUP = """\
# Native build tools and compilers exist only in this intermediate stage.
FROM ${PYTHON_BASE} AS alpine-dependencies
""" + _apk_setup("build-base linux-headers cargo=1.96.1-r0 libffi-dev openssl-dev pkgconf libpq-dev=18.7-r0", "build") + """\
# The base's bundled pip can predate --build-constraint. Authenticate the
# supported installer before any isolated build constraint is consumed.
COPY --from=nija-candidate-support /alpine_runtime_candidate_checks.py /opt/alpine_runtime_candidate_checks.py
RUN printf '%s\\n' \\
      'pip @ https://files.pythonhosted.org/packages/07/25/ee8c38ae72d66b844ce8eb9711ba905dba21ca1a8a0c960057c41cd23337/pip-26.3-py3-none-any.whl --hash=sha256:f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13' \\
      > /opt/nija-pip-bootstrap-requirements.txt && \\
    python -m pip install --disable-pip-version-check --no-cache-dir --no-deps \\
      --only-binary=:all: --require-hashes --report /opt/nija-pip-bootstrap.json \\
      -r /opt/nija-pip-bootstrap-requirements.txt && \\
    python -I -S /opt/alpine_runtime_candidate_checks.py pip-bootstrap \\
      > /opt/nija-pip-bootstrap-verification.json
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
ENV CARGO_BUILD_JOBS=2
ENV OPENSSL_DIR=/usr OPENSSL_NO_VENDOR=1 OPENSSL_STATIC=0
ENV MATURIN_NO_INSTALL_RUST=1 MATURIN_PEP517_ARGS="--compatibility linux"
WORKDIR /app
COPY requirements.txt .
RUN python -I -S /opt/alpine_runtime_candidate_checks.py xgboost-source \\
      --output /opt/nija-xgboost-backport && \\
    c++ --version > /opt/nija-xgboost-backport/compiler-version.txt && \\
    (c++ -std=c++17 -Wall -Wextra -Werror /opt/nija-xgboost-backport/mmap-probe.cc \\
      -o /tmp/nija-mmap-probe > /opt/nija-xgboost-backport/mmap-compile.log 2>&1 \\
      || { cat /opt/nija-xgboost-backport/mmap-compile.log; exit 1; }) && \\
    /tmp/nija-mmap-probe > /opt/nija-xgboost-backport/mmap-probe.json && \\
    cat /opt/nija-xgboost-backport/mmap-probe.json && \\
    rm /tmp/nija-mmap-probe && \\
    (cd /opt/nija-xgboost-backport && find . -type f ! -name SHA256SUMS.txt \\
      -exec sha256sum '{}' ';' > SHA256SUMS.txt)
RUN python -I -S /opt/alpine_runtime_candidate_checks.py source-constraints \\
      --output /opt/nija-source-constraints.txt && \\
    python -I -S /opt/alpine_runtime_candidate_checks.py build-constraints \\
      --output /opt/nija-build-constraints.txt && \\
    python -m pip --version > /opt/nija-build-tool-versions.txt && \\
    rustc --version >> /opt/nija-build-tool-versions.txt && \\
    cargo --version >> /opt/nija-build-tool-versions.txt && \\
    pg_config --version >> /opt/nija-build-tool-versions.txt
"""

_BUILD_FINISH = """\
RUN python -m pip check && \\
    python -I -S /opt/alpine_runtime_candidate_checks.py build && \\
    crypto_library=$(python -I -S /opt/alpine_runtime_candidate_checks.py cryptography-library) && \\
    readelf -d "$crypto_library" > /opt/nija-cryptography-linkage.txt && \\
    grep -Fq 'Shared library: [libssl.so.3]' /opt/nija-cryptography-linkage.txt && \\
    grep -Fq 'Shared library: [libcrypto.so.3]' /opt/nija-cryptography-linkage.txt && \\
    psycopg_library=$(python -I -S /opt/alpine_runtime_candidate_checks.py psycopg-library) && \\
    readelf -d "$psycopg_library" > /opt/nija-psycopg-linkage.txt && \\
    grep -Fq 'Shared library: [libpq.so.5]' /opt/nija-psycopg-linkage.txt && \\
    ! grep -Fq 'psycopg2_binary.libs' /opt/nija-psycopg-linkage.txt && \\
    readelf -d /usr/lib/libpq.so.5 > /opt/nija-libpq-linkage.txt && \\
    grep -Fq 'Shared library: [libssl.so.3]' /opt/nija-libpq-linkage.txt && \\
    grep -Fq 'Shared library: [libcrypto.so.3]' /opt/nija-libpq-linkage.txt && \\
    apk info -vv > /opt/nija-build-apk-installed.txt

"""

_DEPENDENCY_COPY = """\
# Copy complete unchanged runtime dependencies, excluding the build-tool venv.
# COPY merges directories; remove base code and metadata before the verified tree.
RUN rm -rf -- /usr/local/lib/python3.11/site-packages
COPY --from=alpine-dependencies /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=alpine-dependencies /usr/local/bin /usr/local/bin
COPY --from=alpine-dependencies /opt/alpine_runtime_candidate_checks.py /app/scripts/alpine_runtime_candidate_checks.py
COPY --from=alpine-dependencies /opt/nija-pip-install.json /opt/nija-pip-install.json
COPY --from=alpine-dependencies /opt/nija-pip-bootstrap.json /opt/nija-pip-bootstrap.json
COPY --from=alpine-dependencies /opt/nija-pip-bootstrap-requirements.txt /opt/nija-pip-bootstrap-requirements.txt
COPY --from=alpine-dependencies /opt/nija-pip-bootstrap-verification.json /opt/nija-pip-bootstrap-verification.json
COPY --from=alpine-dependencies /opt/nija-build-tools-install.json /opt/nija-build-tools-install.json
COPY --from=alpine-dependencies /opt/nija-build-apk-installed.txt /opt/nija-build-apk-installed.txt
COPY --from=alpine-dependencies /opt/nija-source-build-verification.json /opt/nija-source-build-verification.json
COPY --from=alpine-dependencies /opt/nija-source-constraints.txt /opt/nija-source-constraints.txt
COPY --from=alpine-dependencies /opt/nija-build-constraints.txt /opt/nija-build-constraints.txt
COPY --from=alpine-dependencies /opt/nija-build-tool-versions.txt /opt/nija-build-tool-versions.txt
COPY --from=alpine-dependencies /opt/nija-cryptography-linkage.txt /opt/nija-cryptography-linkage.txt
COPY --from=alpine-dependencies /opt/nija-psycopg-linkage.txt /opt/nija-psycopg-linkage.txt
COPY --from=alpine-dependencies /opt/nija-libpq-linkage.txt /opt/nija-libpq-linkage.txt
COPY --from=alpine-dependencies /opt/nija-xgboost-backport /opt/nija-xgboost-backport
COPY --from=alpine-dependencies /opt/nija-build-apk-evidence /opt/nija-build-apk-evidence
COPY --from=release-metadata /opt/nija-metadata-apk-evidence /opt/nija-metadata-apk-evidence
COPY --from=release-metadata /opt/nija-metadata-apk-installed.txt /opt/nija-metadata-apk-installed.txt
COPY --from=sqlite-backport-builder /opt/nija-sqlite-backport /opt/nija-sqlite-backport
COPY --from=sqlite-backport-builder /opt/nija-sqlite-build-apk-evidence /opt/nija-sqlite-build-apk-evidence
COPY --from=sqlite-backport-builder /opt/nija-sqlite-build-apk-installed.txt /opt/nija-sqlite-build-apk-installed.txt
RUN set -eu; \\
    mkdir /tmp/nija-sqlite-trust; \\
    cp /etc/apk/keys/* /tmp/nija-sqlite-trust/; \\
    cp /opt/nija-sqlite-backport/nija-sqlite-ci.rsa.pub /tmp/nija-sqlite-trust/; \\
    apk --no-network --keys-dir /tmp/nija-sqlite-trust add \\
      /opt/nija-sqlite-backport/packages/nija-experimental/x86_64/sqlite-libs-3.54.1-r100.apk; \\
    rm -rf /tmp/nija-sqlite-trust; \\
    cp /lib/apk/db/installed /opt/nija-runtime-apk-evidence/installed-db; \\
    apk info -vv > /opt/nija-runtime-apk-installed.txt; \\
    (cd /opt/nija-runtime-apk-evidence && find . -type f ! -name SHA256SUMS.txt \\
      -exec sha256sum '{}' ';' > SHA256SUMS.txt)
RUN set -eu; \\
    printf '%s\\n' \\
      'setuptools @ https://files.pythonhosted.org/packages/ef/55/6dc6d6bb953bdfc52519a0059592c52b6e3b8ad51cf8256dffceb55b0610/setuptools-84.2.1-py3-none-any.whl --hash=sha256:ca140b45d5325a9478f880e351484f62fef15f336462e449ca0c03c873d589c2' \\
      > /opt/nija-setuptools-security-upgrade-requirements.txt; \\
    python -m pip install --disable-pip-version-check --no-cache-dir --no-deps --force-reinstall \\
      --only-binary=:all: --require-hashes --report /opt/nija-setuptools-security-upgrade.json \\
      -r /opt/nija-setuptools-security-upgrade-requirements.txt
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
        "--report /opt/nija-pip-install.json -r requirements.txt -c /opt/nija-source-constraints.txt "
        "--build-constraint /opt/nija-build-constraints.txt",
        1,
    )
    source = before + _DEPENDENCY_COPY + dependency_end + after
    source = _replace_once(
        source, "FROM ${PYTHON_BASE} AS release-metadata",
        _SQLITE_SETUP + _BUILD_SETUP + install + _BUILD_FINISH + "FROM ${PYTHON_BASE} AS release-metadata",
    )
    source = _replace_once(source, _GIT_SETUP, _apk_setup("bash git", "metadata"))
    source = _replace_once(
        source, _RUNTIME_SETUP,
        "# Preserve redis-cli diagnostics through the signed distribution package.\n"
        "# The bundled Redis server is inventoried and never launched by this candidate.\n"
        + _apk_setup("bash coreutils findutils grep sed libgcc libstdc++ libgomp redis libpq=18.7-r0", "runtime")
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
    # Scope diagnostics to the exact final-stage block; identical checks may
    # also occur in dependency or metadata stages.
    original = (
        "RUN install -d -m 0700 -o nija -g nija /home/nija /home/nija/.ssh && \\\n"
        "    test \"$(getent passwd nija | cut -d: -f6-7)\" = '/home/nija:/bin/bash' && \\\n"
        "    test -x /bin/bash && \\\n"
        "    test \"$(stat -c '%a' /home/nija/.ssh)\" = '700'"
    )
    diagnostic = original.replace(
        "RUN install -d -m 0700 -o nija -g nija /home/nija /home/nija/.ssh",
        "RUN (install -d -m 0700 -o nija -g nija /home/nija /home/nija/.ssh "
        "|| { echo 'candidate_runtime: directory_install_failed' >&2; exit 1; }) && \\\n"
        # GNU install preserves inherited set-ID bits on directories. Clear
        # those bits explicitly before retaining the exact private-mode check.
        "    (chmod 'u=rwx,go=,a-s,a-t' /home/nija /home/nija/.ssh "
        "|| { echo 'candidate_runtime: directory_mode_failed' >&2; exit 1; })",
        1,
    )
    for assertion, label in (
        ("test \"$(getent passwd nija | cut -d: -f6-7)\" = '/home/nija:/bin/bash'", "account_home_shell"),
        ("test -x /bin/bash", "bash_executable"),
        ("test \"$(stat -c '%a' /home/nija/.ssh)\" = '700'", "ssh_mode"),
    ):
        if diagnostic.count(assertion) != 1:
            raise ValueError("expected one runtime assertion in reviewed block")
        diagnostic = diagnostic.replace(
            assertion,
            "(" + assertion + " || { echo 'candidate_runtime: " + label
            + "_failed' >&2; exit 1; })",
            1,
        )
    source = _replace_once(source, original, diagnostic)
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
        "sqlite_candidate": "Original SQLite 3.54.1 rebuilt as experimental signed r100 on Alpine 3.24.",
        "cryptography_candidate": "Unchanged 50.0.0 source built against signed system OpenSSL; actual linkage must pass.",
        "psycopg_candidate": "Unchanged 2.9.9 source built against signed libpq 18.7-r0 and its system OpenSSL.",
        "xgboost_candidate": "2.0.3 with the upstream mmap portability call backport; original and derived hashes retained.",
        "installer_candidate": "Original hash-pinned pip 26.3 bootstrapped before build constraints; retained in inventory.",
        "package_signer_scope": "Ephemeral CI build-origin key; not independent source review or vendor certification.",
        "known_unresolved_evidence": "Full actual-image compatibility, vulnerability and independent release gates remain enforced.",
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
