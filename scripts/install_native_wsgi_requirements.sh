#!/usr/bin/env bash
# Billing and member-broker only. Trading and container builds use other manifests.
set -euo pipefail
if [[ $# -ne 1 ]]; then
    echo "Expected one native service profile: billing or member-broker." >&2
    exit 2
fi
case "$1" in
    billing|member-broker) manifest="requirements-$1.txt" ;;
    *) echo "Unsupported native service profile." >&2; exit 2 ;;
esac
export NIJA_DEFER_RUNTIME_SITE_HOOKS=1
python -m pip install --disable-pip-version-check -r "$manifest"
# Python 3.11 environments can seed setuptools before pip reads the manifest.
python -m pip uninstall --disable-pip-version-check -y setuptools
python -m pip check
python - <<'PY'
from importlib.metadata import PackageNotFoundError, distribution
from importlib.util import find_spec

try:
    distribution("setuptools")
except PackageNotFoundError:
    pass
else:
    raise SystemExit("Unexpected setuptools distribution in the native runtime.")

for module in ("setuptools", "pkg_resources"):
    if find_spec(module) is not None:
        raise SystemExit(f"Unexpected importable {module} in the native runtime.")
PY
