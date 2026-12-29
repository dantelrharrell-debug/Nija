"""Apply the reviewed /pricing metadata and wording correction to the deployed Pricing chunk.

The canonical React source for nijaaitrading.com is held in IONOS, not in this repository, so this
works on the exact deployed build artifact. Each replacement must match exactly once; otherwise the
build changed and the correction has to be re-reviewed against the new source.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

DEPLOYED_SHA256 = "8b2cec40b715b489bd5609e75d7f9ac4ab623633e6cabf3f13d614f98ade903f"  # pragma: allowlist secret  (public digest of a public build file)

OLD_SCHEMA = (
    '{"@context":"https://schema.org","@type":"Product",name:"NIJA AI Trading",'
    'description:"NIJA AI Trading pricing: a $99 one-time digital course, the planned Founding 100 plan '
    '(enrollment not open) and free options.",brand:{"@type":"Brand",name:"NIJA AI Trading LLC"}}'
)

WEBPAGE_SCHEMA = {
    "@context": "https://schema.org",
    "@type": "WebPage",
    "name": "NIJA Pricing | Trading Education and Planned Membership",
    "description": ("NIJA's $99 one-time Trading Foundations course, free waitlist and planned Founding 100 "
                    "membership at $50/month. Paid membership is not yet open."),
    "url": "https://nijaaitrading.com/pricing",
    "isPartOf": {"@type": "WebSite", "name": "NIJA AI Trading", "url": "https://nijaaitrading.com/"},
}

REPLACEMENTS = (
    (OLD_SCHEMA, json.dumps(WEBPAGE_SCHEMA, separators=(",", ":"), ensure_ascii=False)),
    ('children:"Most Popular"', 'children:"Planned Founding 100"'),
    ('cta:"Buy NIJA Lessons"', 'cta:"Explore Trading Foundations"'),
)

PRESERVED = (
    'price:"$99",period:"one-time"',
    'price:"14 Days Free",period:"then $50/month"',
    'cta:"Join the Founding 100 Waitlist",ctaTo:"/founding-waitlist"',
    'ctaTo:"/trading-foundations"',
)


def correct(chunk: str) -> str:
    """Return the corrected chunk; raise ValueError if the input is not the reviewed build."""
    for old, new in REPLACEMENTS:
        if chunk.count(old) != 1:
            raise ValueError(f"expected exactly one {old[:40]!r}, found {chunk.count(old)}")
        chunk = chunk.replace(old, new)
    for text in PRESERVED:
        if text not in chunk:
            raise ValueError(f"preserved pricing term missing: {text!r}")
    return chunk


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chunk", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    data = args.chunk.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != DEPLOYED_SHA256:
        raise SystemExit(f"{args.chunk} sha256 {digest} is not the reviewed deployed build {DEPLOYED_SHA256}")
    args.out.write_text(correct(data.decode("utf-8")), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
