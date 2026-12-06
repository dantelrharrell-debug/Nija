"""Stage exact distributions from the trading-image installation receipt."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

TARGETS = frozenset({"cryptography", "psycopg2-binary", "sqlalchemy"})
UNIVERSAL_TARGETS = frozenset({"flask", "gunicorn", "requests", "setuptools", "stripe"})
UNIVERSAL_TAGS = frozenset({"py3", "py2.py3"})
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+!-]{0,199}\Z")
MAX_WHEEL = 32 * 1024 * 1024
MAX_METADATA = 4 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url, limit):
    with build_opener(NoRedirect()).open(url, timeout=30) as result:
        content = result.read(limit + 1)
    if len(content) > limit:
        raise ValueError("oversized_response")
    return content


def name_key(value):
    return re.sub(r"[-_.]+", "-", value).lower()


def _wheel_matches(name, version, filename):
    if not COMPONENT.fullmatch(filename) or not filename.endswith(".whl"):
        return False
    parts = filename[:-4].split("-")
    if len(parts) not in (5, 6) or name_key(parts[0]) != name or parts[1] != version:
        return False
    if len(parts) == 6 and not re.fullmatch(r"[0-9][A-Za-z0-9_]*", parts[2]):
        return False
    python_tag, abi, platform = parts[-3:]
    if name in UNIVERSAL_TARGETS:
        return python_tag in UNIVERSAL_TAGS and abi == "none" and platform == "any"
    return all(re.fullmatch(r"(?:manylinux|musllinux|linux)[a-z0-9_]*_x86_64", tag)
               for tag in platform.split("."))


def select(receipt, commit, image, *, include_universal=False):
    if (not re.fullmatch(r"[a-f0-9]{40}", commit)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)
            or receipt.get("commit") != commit or receipt.get("image_digest") != image):
        raise ValueError("receipt_identity_mismatch")
    targets = TARGETS | UNIVERSAL_TARGETS if include_universal else TARGETS
    rows = {}
    for entry in receipt["pip_install_artifacts"]:
        key = name_key(entry["name"])
        if key not in targets:
            continue
        name, version, filename, digest = (
            key, entry["version"], entry["filename"], entry["sha256"],
        )
        if (key in rows or not COMPONENT.fullmatch(version)
                or not _wheel_matches(name, version, filename)
                or not SHA256.fullmatch(digest)):
            raise ValueError("invalid_wheel_identity")
        rows[key] = (name, version, filename, digest)
    if rows.keys() != targets:
        raise ValueError("incomplete_wheel_coverage")
    return [rows[key] for key in sorted(rows)]


def authenticated_wheel(row, get=fetch):
    name, version, filename, digest = row
    metadata = json.loads(get(f"https://pypi.org/pypi/{name}/{version}/json", MAX_METADATA))
    matches = [item for item in metadata["urls"] if item.get("filename") == filename]
    if len(matches) != 1:
        raise ValueError("wheel_not_uniquely_published")
    match = matches[0]
    size, url = match.get("size"), match.get("url")
    parts = urlsplit(url)
    if (match.get("yanked") is not False or match["digests"].get("sha256") != digest
            or type(size) is not int or not 0 < size <= MAX_WHEEL
            or parts.scheme != "https" or parts.netloc != "files.pythonhosted.org"
            or parts.query or parts.fragment or parts.path.rsplit("/", 1)[-1] != filename):
        raise ValueError("published_wheel_identity_mismatch")
    content = get(url, size)
    if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("downloaded_wheel_digest_mismatch")
    return content


def main(args):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("commit")
    parser.add_argument("image")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--include-universal", action="store_true")
    options = parser.parse_args(args)
    try:
        path = options.receipt
        if path.stat().st_size > MAX_METADATA:
            raise ValueError("oversized_receipt")
        rows = select(json.loads(path.read_text(encoding="utf-8")), options.commit, options.image,
                      include_universal=options.include_universal)
        target = options.directory
        target.mkdir(mode=0o700)
        for row in rows:
            out = target / row[2]
            content = authenticated_wheel(row)
            with out.open("xb") as handle:
                handle.write(content)
        return 0
    except (OSError, URLError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # Report stable categories, never untrusted URLs, paths or payloads.
        print("Exact-wheel preparation denied (" + type(exc).__name__ + ").", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
