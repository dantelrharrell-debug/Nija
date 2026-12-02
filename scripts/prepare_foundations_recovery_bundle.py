"""Offline preparation of verified Foundations assets; no database or network writes."""
import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

from course_portal import ALLOWED, validate_bundle

def prepare_bundle(source, destination):
    source, destination = Path(source), Path(destination)
    files = {}
    for path in source.iterdir():
        if path.is_file() and not path.is_symlink() and path.suffix.lower() in (".pdf", ".mp3"):
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest in ALLOWED.values():
                files[digest] = path
    if set(files) != set(ALLOWED.values()):
        raise ValueError("original_asset_inventory_incomplete")
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        candidate = Path(staging) / "bundle.zip"
        with zipfile.ZipFile(candidate, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, digest in sorted(ALLOWED.items()):
                archive.write(files[digest], name)
            archive.writestr("file_manifest.json", json.dumps([
                {"filename": name, "sha256": digest} for name, digest in sorted(ALLOWED.items())
            ]))
        digest = validate_bundle(candidate.read_bytes())
        candidate.chmod(0o600)
        os.link(candidate, destination)
    return digest

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print("Verified bundle SHA256:", prepare_bundle(args.source, args.destination))
