#!/usr/bin/env python3
"""Write a draft CVE-2026-119586 OpenVEX statement bound to one exact scanned image ID.

The reviewed template (docs/security/vex/CVE-2026-119586.openvex.json) fixes the vulnerability, status,
justification and the exact sqlite-libs subcomponent. Only the product digest is replaced with the image
ID that was actually built and scanned, so the digest can never drift from the scan the way a committed
static digest does. The output is evidence for owner approval and independent attestation: it is never
passed to a scanner and applies or waives nothing. Run validate_vex_image_binding.py on the result to
check it against the exact image filesystem.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")


def bind(template: dict, image_id: str, product_name: str, source: str, now: str) -> dict:
    """Return a copy of the single-statement template whose only product is ``image_id``."""
    if not IMAGE_ID.fullmatch(image_id):
        raise ValueError("invalid_image_id")
    if not NAME.fullmatch(product_name):
        raise ValueError("invalid_product_name")
    statements = template.get("statements")
    if not isinstance(statements, list) or len(statements) != 1:
        raise ValueError("template_must_have_one_statement")
    statement = statements[0]
    if (statement.get("vulnerability", {}).get("name") != "CVE-2026-119586"
            or statement.get("status") != "not_affected"
            or statement.get("justification") != "vulnerable_code_not_present"):
        raise ValueError("template_statement_changed")
    products = statement.get("products")
    if not isinstance(products, list) or len(products) != 1 or len(products[0].get("subcomponents") or []) != 1:
        raise ValueError("template_must_have_one_product_and_subcomponent")
    out = copy.deepcopy(template)
    purl = f"pkg:oci/{product_name}@{quote(image_id, safe='')}?arch=amd64"
    product = out["statements"][0]["products"][0]
    product["@id"] = purl
    product["identifiers"] = {"purl": purl}
    out["@id"] = f"{template.get('@id', 'urn:nija:vex')}#{image_id}"
    out["timestamp"] = now
    out["author"] = ("NIJA build-time draft bound to the scanned image (not consumed by any scanner until "
                     "owner approval and independent attestation)")
    out["statements"][0]["impact_statement"] = (
        f"Bound only to image {image_id} ({source}) and the sqlite-libs subcomponent above. The flaw is in the "
        "sqlite3 command-line shell's .recover output; validate_vex_image_binding.py must show no sqlite3 CLI "
        "entry, no recover code in the library and the reviewed library hash on this exact image. Any other "
        "image, digest, package version or architecture is out of scope.")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--product-name", required=True)
    parser.add_argument("--source", required=True, help="where the image was built and scanned")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    vex = bind(json.loads(args.template.read_text(encoding="utf-8")), args.image_id, args.product_name,
               args.source, now)
    args.output.write_text(json.dumps(vex, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"draft VEX bound to {args.image_id}; not applied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
