"""Prepare only reviewed, explicitly allowed source files for Vercel Preview."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

SERVICE_FILES = (
    "vercel.json",
    "vercel_services/api/app.py",
    "vercel_services/api/requirements.txt",
    "vercel_services/game/app.py",
    "vercel_services/game/requirements.txt",
    "vercel_services/revenue/app.py",
    "vercel_services/revenue/requirements.txt",
)
REVENUE = {
    "revenue_command_center/app.py": "bundled_dashboard.py",
    "revenue_command_center/index.html": "index.html",
    "permanent_capital.py": "permanent_capital.py",
    "permanent_capital_evidence.py": "permanent_capital_evidence.py",
}
FRONTEND = Path("web/trading-challenge/v515")
FRONTEND_FILES = ("index.html", "package.json", "package-lock.json", "vite.config.js")


def allowed_files(root: Path) -> dict[Path, Path]:
    files = {Path(name): Path(name) for name in SERVICE_FILES}
    files.update({
        Path(source): Path("vercel_services/revenue") / dest
        for source, dest in REVENUE.items()
    })
    for name in FRONTEND_FILES:
        files[FRONTEND / name] = FRONTEND / name
    for directory, extensions in (
        ("src", {".js", ".jsx", ".mjs", ".css", ".svg"}),
        ("public", {".svg", ".png", ".ico", ".webp", ".woff2"}),
        ("offline_tiq_premium", {".mjs"}),
    ):
        base = root / FRONTEND / directory
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                raise ValueError("Symbolic links are not allowed in preview source")
            if (
                path.is_file() and path.suffix in extensions
                and not any(part.startswith(".") for part in path.relative_to(base).parts)
                and not path.stem.endswith(("_test", ".test"))
            ):
                rel = path.relative_to(root)
                files[rel] = rel
    return files


def stage(root: Path, output: Path) -> dict[str, str]:
    root = root.resolve()
    destination = output.resolve()
    if destination == root or root in destination.parents or output.exists():
        raise ValueError("Use a new staging directory outside the checkout")
    files = allowed_files(root)
    for path in files:
        source = root / path
        if (
            not source.is_file() or source.is_symlink()
            or source.resolve() != source or root not in source.parents
        ):
            raise ValueError("Preview source is missing or not a regular checked-in path")
    manifest = {}
    destination.mkdir(mode=0o700, parents=False)
    for rel, dest in sorted(files.items()):
        target = destination / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, target)
        manifest[dest.as_posix()] = hashlib.sha256(target.read_bytes()).hexdigest()
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(stage(Path(__file__).resolve().parents[1], args.output), indent=2))


if __name__ == "__main__":
    main()
