#!/usr/bin/env python3
"""Derive isolated Alpine candidates for the API, dashboard and gateway images.

The production Dockerfiles are not edited. Each candidate reuses the exact
reviewed ``alpine-dependencies`` stage of the primary Alpine candidate (hashed
installer bootstrap, source constraints, linkage checks) in place of the
Debian dependency builder, and installs the same signed SQLite 3.54.1-r100
backport (upstream check-in e21c5bc59ae6 schema hardening) that the primary
candidate builds, replacing Alpine 3.24's sqlite-libs 3.53.4, which accepts a
hostile ``sqlite_schema``. Application code, health checks, users, ports and
entrypoints are preserved. A candidate does not authorize deployment or
certify vulnerability gates.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare_alpine_runtime_candidate import PYTHON_BASE, prepare_candidate  # noqa: E402

_SQLITE_START = "FROM ${PYTHON_BASE} AS sqlite-backport-builder"
_SQLITE_END = "FROM scratch AS sqlite-review-evidence"
_SQLITE_APK = "sqlite-libs-3.54.1-r100"
_DEPS_START = "FROM ${PYTHON_BASE} AS alpine-dependencies"
_DEPS_END = "FROM ${PYTHON_BASE} AS release-metadata"
_RUNTIME_PACKAGES = "libgcc libstdc++ libgomp libpq=18.7-r0"
_WHEEL_LIBPQ = "# The pinned psycopg2-binary wheel provides its own libpq in the application venv."
_ALPINE_LIBPQ = "# psycopg2 is built against the signed Alpine libpq, the only PostgreSQL runtime library."
_SETUPTOOLS = re.compile(
    r"(?:^# .*\n)*"
    r'^RUN /usr/local/bin/python -m pip install --no-cache-dir --disable-pip-version-check "setuptools==84\.1\.0" \\\n'
    r"(?:    && .*\\\n)*    && .*\n",
    re.MULTILINE,
)
_DEPENDENCY_COPY = """\
# Replace the base interpreter's packages with the verified Alpine build; the
# dependency stage removed pip and setuptools after building.
RUN rm -rf -- /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/ensurepip \\
      /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.11
COPY --from=alpine-dependencies /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=alpine-dependencies /usr/local/bin /usr/local/bin
COPY --from=alpine-dependencies /opt/nija-pip-install.json /opt/nija-pip-install.json
COPY --from=alpine-dependencies /opt/nija-psycopg-linkage.txt /opt/nija-psycopg-linkage.txt
RUN python -I -c "import importlib.util as u; assert u.find_spec('pip') is None and u.find_spec('setuptools') is None"
"""

_SQLITE_INSTALL = f"""\
COPY --from=sqlite-backport-builder /opt/nija-sqlite-backport/package-verification.json /opt/nija-sqlite-backport/package-verification.json
COPY --from=sqlite-backport-builder /opt/nija-sqlite-backport/SHA256SUMS.txt /opt/nija-sqlite-backport/SHA256SUMS.txt
RUN --mount=type=bind,from=sqlite-backport-builder,source=/opt/nija-sqlite-backport,target=/mnt/sqlite-build,ro set -eu; \\
    mkdir /tmp/nija-sqlite-trust; \\
    cp /etc/apk/keys/* /tmp/nija-sqlite-trust/; \\
    cp /mnt/sqlite-build/nija-sqlite-ci.rsa.pub /tmp/nija-sqlite-trust/; \\
    apk --no-network --keys-dir /tmp/nija-sqlite-trust add \\
      /mnt/sqlite-build/packages/nija-experimental/x86_64/{_SQLITE_APK}.apk; \\
    rm -rf /tmp/nija-sqlite-trust; \\
    apk list -I sqlite-libs | grep -q '^{_SQLITE_APK} '
"""
_RUNTIME_APK = re.compile(r"^RUN apk upgrade --no-cache && apk add --no-cache .*\n(?:    && .*\n)*", re.MULTILINE)

_REPLACEMENTS = {
    "Dockerfile.api": (
        ("RUN apt-get update && apt-get upgrade -y \\\n"
         "    && ! dpkg-query -W -f='${binary:Package} ${db:Status-Status}\\n' curl libcurl4t64 libpq5 2>/dev/null \\\n"
         "       | grep -Eq '^(curl|libcurl4t64|libpq5)(:[a-z0-9-]+)? installed$' \\\n"
         "    && rm -rf /var/lib/apt/lists/*",
         f"RUN apk upgrade --no-cache && apk add --no-cache bash {_RUNTIME_PACKAGES} \\\n"
         "    && ! apk info -e curl && ! apk info -e libcurl"),
        ('RUN /opt/venv/bin/python -I -c "import psycopg2"', 'RUN python -I -c "import psycopg2"'),
        (_WHEEL_LIBPQ, _ALPINE_LIBPQ),
        ("RUN useradd -m -u 1000 nija && chown -R nija:nija /app",
         "RUN adduser -D -u 1000 nija && chown -R nija:nija /app"),
    ),
    "Dockerfile.dashboard": (
        ("RUN apt-get update && apt-get upgrade -y \\\n"
         "    && ! dpkg-query -W -f='${binary:Package} ${db:Status-Status}\\n' perl libperl5.40 libpq5 2>/dev/null \\\n"
         "       | grep -Eq '^(perl|libperl5[.]40|libpq5)(:[a-z0-9-]+)? installed$' \\\n"
         "    && rm -rf /var/lib/apt/lists/*",
         f"RUN apk upgrade --no-cache && apk add --no-cache {_RUNTIME_PACKAGES} \\\n"
         "    && ! apk info -e perl"),
        ('RUN /opt/venv/bin/python -I -c "import psycopg2"', 'RUN python -I -c "import psycopg2"'),
        (_WHEEL_LIBPQ, _ALPINE_LIBPQ),
        ("RUN groupadd --gid 10001 dashboard && \\\n"
         "    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \\\n"
         "        --shell /usr/sbin/nologin dashboard && \\",
         "RUN addgroup -g 10001 dashboard && \\\n"
         "    adduser -D -H -u 10001 -G dashboard -h /nonexistent -s /sbin/nologin dashboard && \\"),
    ),
    "Dockerfile.gateway": (
        ("RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*",
         f"RUN apk upgrade --no-cache && apk add --no-cache {_RUNTIME_PACKAGES} \\\n"
         "    && ! apk info -e redis"),
        ("RUN groupadd --gid 10001 nija-gateway \\\n"
         "    && useradd --uid 10001 --gid 10001 --no-create-home nija-gateway \\",
         "RUN addgroup -g 10001 nija-gateway \\\n"
         "    && adduser -D -H -u 10001 -G nija-gateway nija-gateway \\"),
    ),
}


def dependency_stage(primary_source: str) -> str:
    """Return the reviewed primary-candidate SQLite backport and dependency stages verbatim."""
    candidate = prepare_candidate(primary_source)
    for start, end in ((_SQLITE_START, _SQLITE_END), (_DEPS_START, _DEPS_END)):
        if candidate.count(start) != 1 or candidate.count(end) != 1:
            raise ValueError("unrecognized primary candidate stage")
    sqlite = _SQLITE_START + candidate.split(_SQLITE_START, 1)[1].split(_SQLITE_END, 1)[0]
    if _SQLITE_APK + ".apk" not in sqlite:
        raise ValueError("primary candidate no longer builds the reviewed SQLite backport")
    return sqlite + _DEPS_START + candidate.split(_DEPS_START, 1)[1].split(_DEPS_END, 1)[0]


def prepare_service_candidate(name: str, source: str, deps_stage: str) -> str:
    """Return the Alpine candidate for one service Dockerfile, failing on drift."""
    if name not in _REPLACEMENTS:
        raise ValueError("unsupported service Dockerfile")
    if len(re.findall(r"^ARG PYTHON_BASE=.+$", source, flags=re.MULTILINE)) != 1:
        raise ValueError("expected one global Python base argument")
    source = re.sub(r"^ARG PYTHON_BASE=.+$", "ARG PYTHON_BASE=" + PYTHON_BASE,
                    source, count=1, flags=re.MULTILINE)
    builder = re.search(r"^FROM \$\{PYTHON_BASE\} AS deps-builder\n(?:(?!FROM ).*\n)*", source, re.MULTILINE)
    if builder is None or source.count("FROM ${PYTHON_BASE} AS deps-builder") != 1:
        raise ValueError("expected one Debian dependency builder stage")
    source = source.replace(builder.group(0), deps_stage, 1)
    if len(_SETUPTOOLS.findall(source)) != 1:
        raise ValueError("expected the reviewed global setuptools pin")
    source = _SETUPTOOLS.sub("", source, count=1)
    for old, new in _REPLACEMENTS[name]:
        if source.count(old) != 1:
            raise ValueError("unrecognized reviewed instruction in " + name)
        source = source.replace(old, new, 1)
    venv_copy = "COPY --from=deps-builder /opt/venv /opt/venv\n"
    if source.count(venv_copy) != 1:
        raise ValueError("expected one dependency copy")
    source = source.replace(venv_copy, _DEPENDENCY_COPY, 1)
    runtime_apk = _RUNTIME_APK.findall(source)
    if len(runtime_apk) != 1 or deps_stage.count(_SQLITE_START) != 1:
        raise ValueError("expected one runtime package step and the SQLite backport stage")
    source = source.replace(runtime_apk[0], runtime_apk[0] + _SQLITE_INSTALL, 1)
    if any(token in source for token in ("apt-get ", "dpkg-query ", "groupadd ", "useradd ", "usermod ",
                                         "deps-builder", "/opt/venv/bin/python")):
        raise ValueError("unconverted distribution-specific instruction")
    return source


def main() -> None:
    """Write candidates outside the production recipes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    deps_stage = dependency_stage(Path("Dockerfile").read_text(encoding="utf-8"))
    for name in _REPLACEMENTS:
        candidate = prepare_service_candidate(name, Path(name).read_text(encoding="utf-8"), deps_stage)
        output = args.output_dir / (name + ".alpine")
        output.write_text(candidate, encoding="utf-8")
        ignore = Path(name + ".dockerignore")
        if ignore.is_file():
            # BuildKit reads <Dockerfile>.dockerignore beside the Dockerfile it builds.
            Path(str(output) + ".dockerignore").write_bytes(ignore.read_bytes())


if __name__ == "__main__":
    main()
