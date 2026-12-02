"""Prepare private video catalog from verified inventory; no network or database writes."""
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

def prepare(source, root, inventory):
    source, root = Path(source), Path(root)
    if root.is_symlink() or not root.is_absolute() or root.resolve() != root:
        raise ValueError("unsafe_root")
    entries = []
    if len(inventory) != 10:
        raise ValueError("expected_ten_videos")
    for item in inventory:
        name, digest, size = item["filename"], item["sha256"], item["size_bytes"]
        if Path(name).name != name or not name.endswith(".mp4") or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("invalid_inventory")
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("invalid_source")
        with path.open("rb") as f:
            if path.stat().st_size != size or hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError("source_mismatch")
        entries.append({"id": item["id"], "title": item["title"], "sha256": digest, "size_bytes": size})
    import re
    if len({e["id"] for e in entries}) != 10 or len({e["sha256"] for e in entries}) != 10:
        raise ValueError("duplicate_video")
    for e in entries:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", e["id"]) or not e["title"].strip() or len(e["title"]) > 120:
            raise ValueError("invalid_catalog_entry")
    with tempfile.TemporaryDirectory(dir=root) as staging:
        for item in inventory:
            target = root / (item["sha256"] + ".mp4")
            candidate = Path(staging) / target.name
            if not target.exists():
                shutil.copyfile(source / item["filename"], candidate)
                candidate.chmod(0o640)
                with candidate.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != item["sha256"]:
                        raise ValueError("copy_mismatch")
                    os.fsync(f.fileno())
                os.link(candidate, target)
            if target.is_symlink() or not target.is_file():
                raise ValueError("invalid_destination")
            with target.open("rb") as f:
                if target.stat().st_size != item["size_bytes"] or hashlib.file_digest(f, "sha256").hexdigest() != item["sha256"]:
                    raise ValueError("destination_conflict")
        raw = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()
        candidate = Path(staging) / "manifest.json"
        candidate.write_bytes(raw)
        candidate.chmod(0o640)
        target = root / "manifest.json"
        if target.exists():
            if target.is_symlink() or target.read_bytes() != raw:
                raise ValueError("manifest_conflict")
        else:
            os.link(candidate, target)
    return hashlib.sha256(raw).hexdigest()

if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("root", type=Path)
    p.add_argument("inventory", type=Path)
    a = p.parse_args()
    print("Video manifest SHA256:", prepare(a.source, a.root, json.loads(a.inventory.read_text())))
